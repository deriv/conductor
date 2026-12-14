"""Shared command-line validation helpers for allowed-path agents."""

import math
import os
import re
import shlex
import tempfile
from collections import Counter
from urllib.parse import urlparse

from src.config.settings import settings
from src.logging import get_logger
from src.logging.sanitizer import sanitize_command_for_logging
from src.utils.command_line_constants import (
    BLOCKED_PATHS,
    BLOCKED_SEQUENCES,
    CREDENTIAL_FILE_PATTERNS,
    DANGEROUS_CONTENT_PATTERNS,
    GH_PROJECT_ALLOWED_SUBCOMMANDS,
    GH_PROJECT_SUBCOMMAND_INDEX,
    GH_REPO_ACTION_INDEX,
    GIT_WRITE_SUBCOMMANDS,
    LOCAL_PLAYWRIGHT_NODE_SDK,
    MAX_LINE_LENGTH,
    MAX_SCRIPT_SIZE_BYTES,
    MAX_STRING_ENTROPY,
    MIN_INTERPRETER_COMMAND_LENGTH,
    PLAYWRIGHT_TEST_PIN,
    SAFE_COMMANDS,
    SHELL_METACHARACTERS,
    is_filesystem_root_path,
    resolve_command_path,
)
from src.utils.ephemeral_tooling_paths import (
    is_ephemeral_tooling_path,
    is_executor_exec_root,
    is_system_temp_root,
    map_temp_path_to_session_workspace,
)
from src.utils.git_command_safety import (
    git_config_positionals,
    is_blocked_git_config_key,
    is_git_config_write,
    validate_shared_git_guards,
)
from src.utils.github import validate_github_organization
from src.utils.session_workspace import current_session_workspace

logger = get_logger(__name__)

ALLOWED_DOMAINS = settings.allowed_domains_list
ALLOWED_PATHS = settings.allowed_paths_list  # nosec


def validate_path(path: str) -> bool:  # noqa: PLR0911, PLR0912
    """Validate filesystem path against allowed paths plus system temp."""
    try:
        sanitized_path = path.strip()

        for char in SHELL_METACHARACTERS:
            if char in sanitized_path:
                logger.warning(
                    "path_contains_shell_metacharacter", char=char, path=path
                )
                return False

        for seq in BLOCKED_SEQUENCES:
            if seq in sanitized_path:
                logger.warning("path_contains_blocked_sequence", seq=seq, path=path)
                return False

        sanitized_path = sanitized_path.replace("\\", "")
        while "//" in sanitized_path:
            sanitized_path = sanitized_path.replace("//", "/")

        if ".." in sanitized_path or "~" in sanitized_path:
            logger.warning("path_contains_traversal_sequence", path=path)
            return False

        abs_path = os.path.abspath(sanitized_path)

        try:
            real_path = os.path.realpath(abs_path, strict=False)
            real_path = real_path.removeprefix("/private").removeprefix(
                "/System/Volumes/Data"
            )
        except (OSError, RuntimeError) as exc:
            logger.warning("cannot_resolve_path", path=path, error=exc)
            real_path = abs_path.removeprefix("/private").removeprefix(
                "/System/Volumes/Data"
            )

        # Credential/secret file patterns are blocked unconditionally, even
        # inside an otherwise-allowed root (session workspace or
        # ALLOWED_PATHS entry) — an allowed working directory should never
        # make SSH keys, cloud credentials, or shell history readable.
        for pattern in CREDENTIAL_FILE_PATTERNS:
            if pattern in real_path:
                logger.warning(
                    "path_blocked_credential_pattern",
                    real_path=real_path,
                    pattern=pattern,
                )
                return False

        # When a per-session workspace is bound, it is the *only* allowed root —
        # this isolates concurrent requests from each other's files. Falls back
        # to the broad allow-list below when no workspace is bound.
        ws_root = current_session_workspace()
        if ws_root is not None:
            ws_real = (
                os.path.realpath(ws_root)
                .removeprefix("/private")
                .removeprefix("/System/Volumes/Data")
            )
            if real_path == ws_real or real_path.startswith(ws_real + "/"):
                logger.debug(
                    "path_validation_passed_session_scope", real_path=real_path
                )
                return True
            if map_temp_path_to_session_workspace(real_path) is not None:
                mapped = map_temp_path_to_session_workspace(real_path)
                if mapped is not None:
                    mapped_real = (
                        os.path.realpath(mapped, strict=False)
                        .removeprefix("/private")
                        .removeprefix("/System/Volumes/Data")
                    )
                    if mapped_real == ws_real or mapped_real.startswith(
                        ws_real + os.sep
                    ):
                        logger.debug(
                            "path_validation_passed_temp_scope",
                            real_path=real_path,
                            mapped_path=mapped_real,
                        )
                        return True
                logger.debug(
                    "path_validation_passed_temp_scope",
                    real_path=real_path,
                )
                return True
            if is_executor_exec_root(real_path):
                logger.debug(
                    "path_validation_passed_executor_exec_root", real_path=real_path
                )
                return True
            if is_system_temp_root(real_path):
                logger.debug(
                    "path_validation_passed_system_temp_root", real_path=real_path
                )
                return True
            logger.warning(
                "path_outside_session_workspace", real_path=real_path, ws_real=ws_real
            )
            return False

        is_allowed = False

        temp_dir = tempfile.gettempdir()
        try:
            temp_real = (
                os.path.realpath(temp_dir, strict=False)
                .removeprefix("/private")
                .removeprefix("/System/Volumes/Data")
            )
        except (OSError, RuntimeError):
            temp_real = temp_dir
        if real_path == temp_real or real_path.startswith(temp_real + "/"):
            is_allowed = True

        if not is_allowed:
            for allowed in ALLOWED_PATHS:
                if real_path == allowed or real_path.startswith(allowed + "/"):
                    is_allowed = True
                    break

        if not is_allowed:
            for blocked in BLOCKED_PATHS:
                if (
                    real_path == blocked
                    or real_path.startswith(blocked + "/")
                    or blocked in real_path
                ):
                    logger.warning(
                        "path_blocked_matches", real_path=real_path, blocked=blocked
                    )
                    return False

            logger.warning("path_not_in_allowlist", real_path=real_path)
            return False

        logger.debug("path_validation_passed", real_path=real_path)
        return True
    except Exception as exc:
        logger.error("path_validation_error_for", path=path, error=exc)
        return False


def _validate_url(url: str) -> bool:  # noqa: PLR0911
    """Validate URLs with strict domain checking, supporting HTTPS and SSH."""
    try:
        for char in SHELL_METACHARACTERS:
            if char in url:
                logger.warning("url_contains_shell_metacharacter", url=url)
                return False

        if "@" in url and ":" in url and "://" not in url:
            try:
                user_host_part = url.split(":", 1)[0]
                if "@" in user_host_part:
                    domain = user_host_part.split("@", 1)[1]
                    if domain in ALLOWED_DOMAINS:
                        return True
                    for allowed_domain in ALLOWED_DOMAINS:
                        if domain.endswith(f".{allowed_domain}"):
                            return True
                    logger.warning("ssh_url_domain_not_allowed", domain=domain)
                    return False
            except Exception:  # nosec
                pass

        parsed = urlparse(url)
        if parsed.scheme != "https":
            logger.warning("url_scheme_not_allowed", scheme=parsed.scheme)
            return False

        if parsed.netloc in ALLOWED_DOMAINS:
            return True

        for allowed_domain in ALLOWED_DOMAINS:
            if parsed.netloc.endswith(f".{allowed_domain}"):
                return True

        logger.warning("url_domain_not_allowed", netloc=parsed.netloc)
        return False
    except Exception as exc:
        logger.error("url_validation_error", error=exc)
        return False


def _validate_dangerous_flags(command_name: str, command: list[str]) -> bool:  # noqa: PLR0912
    dangerous_flags_map = {
        # -f removed from SAFE_COMMANDS; also block combined forms like -rf.
        "rm": ["-rf", "-fr", "--recursive", "--force", "-f"],
        "rmdir": ["-rf", "-fr", "--recursive", "--force"],
        "find": ["-exec", "-execdir", "-delete", "-ok"],
        "sed": ["-i", "--in-place"],
        # cp: -p (preserve setuid bits) and -a (archive = -rpd) are removed
        # from SAFE_COMMANDS; also block long-form aliases.
        "cp": ["--preserve", "--archive"],
        # mv: -f is removed (prevents silent overwrite of protected paths).
        "mv": ["-f", "--force"],
    }
    if command_name in dangerous_flags_map:
        for flag in dangerous_flags_map[command_name]:
            if flag in command:
                logger.warning(
                    "dangerous_flag_not_allowed_for",
                    flag=flag,
                    command_name=command_name,
                )
                return False
    if command_name in ["rm", "rmdir"]:
        for arg in command[1:]:
            if (
                arg.startswith("-")
                and not arg.startswith("--")
                and "r" in arg
                and "f" in arg
            ):
                logger.warning(
                    "dangerous_flag_combination_not_allowed_for",
                    arg=arg,
                    command_name=command_name,
                )
                return False

    # Block `mv` targeting `.git` — moving files into the git object store can
    # corrupt the repository or introduce malicious hooks.
    if command_name == "mv":
        for arg in command[1:]:
            if arg.startswith("-"):
                continue
            normalized = os.path.normpath(arg)
            if (
                "/.git" in normalized
                or normalized.endswith("/.git")
                or os.path.basename(normalized) == ".git"
            ):
                logger.warning("mv_attempt_to_move_into_git_directory_blocked", arg=arg)
                return False

    return True


def _is_find_glob_pattern(arg: str, prev_flag: str) -> bool:
    """Return True when a ``find`` argument is a name/path pattern, not a filesystem path."""
    if prev_flag in {
        "-name",
        "-iname",
        "-path",
        "-ipath",
        "-regex",
        "-iregex",
    }:
        return True
    return any(ch in arg for ch in "*?[")


def _is_shell_redirect(arg: str) -> bool:
    """Check if an argument is a shell redirect token (e.g. 2>/dev/null, >/dev/null)."""
    return bool(re.match(r"^\d*>{1,2}|^&>|^>&", arg))


def _is_node_modules_bin(path: str) -> bool:
    """True for npm local CLIs under ``…/node_modules/.bin/…``."""
    normalized = os.path.normpath(path).replace("\\", "/")
    return (
        "/node_modules/.bin/" in f"/{normalized.strip('/')}/"
        or normalized.startswith("node_modules/.bin/")
    )


def _validate_file_paths(
    command_name: str,
    command: list[str],
    working_directory: str | None = None,
) -> bool:
    """Validate path arguments for commands that operate on paths."""
    path_commands = [
        "cat",
        "ls",
        "find",
        "mkdir",
        "touch",
        "head",
        "tail",
        "tree",
        "file",
        "stat",
        "grep",
        "rg",
        "ag",
        "diff",
    ]

    if command_name not in path_commands:
        return True

    prev_flag = ""
    for arg in command[1:]:
        if arg.startswith("-"):
            prev_flag = arg
            continue

        # Shell redirect tokens (e.g. 2>/dev/null) are not file paths.
        if _is_shell_redirect(arg):
            prev_flag = ""
            continue

        if is_filesystem_root_path(arg):
            logger.warning(
                "filesystem_root_search_blocked", command_name=command_name, arg=arg
            )
            return False

        # grep/rg/ag: non-absolute args are search patterns, not file paths.
        # Only validate absolute path arguments for these commands.
        if command_name in ["grep", "rg", "ag"] and not arg.startswith("/"):
            prev_flag = ""
            continue

        path_arg = resolve_command_path(arg, working_directory)

        # find: skip glob/name patterns; validate only search roots and path literals.
        if command_name == "find":
            if _is_find_glob_pattern(arg, prev_flag):
                prev_flag = ""
                continue
            if not path_arg.startswith("/"):
                if "/" in path_arg and not validate_path(path_arg):
                    logger.warning(
                        "invalid_path_in", command_name=command_name, arg=arg
                    )
                    return False
                prev_flag = ""
                continue

        if "/" in path_arg or path_arg in [".", ".."]:
            if not validate_path(path_arg):
                logger.warning(
                    "path_validation_failed_for", command_name=command_name, arg=arg
                )
                return False
        prev_flag = ""

    return True


def _validate_git_push_syntax(command: list[str]) -> bool:
    """Validate git push commands to prevent branch/tag deletion syntax."""
    if len(command) < 2 or command[1] != "push":
        return True

    for arg in command[2:]:
        if arg.startswith("-"):
            continue
        if arg.startswith(":"):
            logger.warning(
                f"Blocked git push deletion syntax: '{arg}'. "
                "Branch deletion is not allowed."
            )
            return False
        if ":refs/heads/" in arg or ":refs/tags/" in arg:
            parts = arg.split(":")
            if len(parts) == 2 and (parts[0] == "" or parts[0] == "+"):
                logger.warning(
                    f"Blocked git push deletion refspec: '{arg}'. "
                    "Branch/tag deletion is not allowed."
                )
                return False
    return True


def _validate_git_config_keys(command: list[str]) -> bool:
    """Reject `git config` *writes* of keys that make git run a command.

    `git config <key> <value>` with no flag writes the repository-local config,
    so checking only the explicit write flags misses the default case. Reads
    (`git config <key>`, `git config --get <key>`) stay allowed.
    """
    if not is_git_config_write(command):
        return True
    positionals = git_config_positionals(command)
    if positionals and is_blocked_git_config_key(positionals[0]):
        logger.warning("git_config_key_blocked", key=positionals[0])
        return False
    return True


def _shared_git_guards(command: list[str]) -> bool:
    """Apply the git guards shared with the other command-line policies."""
    return validate_shared_git_guards(
        command,
        validate_url=_validate_url,
        validate_github_org=lambda url: validate_github_organization(
            url,
            allowed_github_orgs=settings.ALLOWED_GITHUB_ORGS,
            logger=logger,
        ),
        logger=logger,
    )


def _validate_git_commands(  # noqa: PLR0911, PLR0912
    command_name: str,
    subcommand: str | None,
    command: list[str],
) -> bool:
    """Validate git commands with strict security controls."""
    if command_name != "git":
        return True

    if not _shared_git_guards(command):
        return False

    if not subcommand:
        # Allow `git --version` as a version probe (no-op subcommand).
        if "--version" in command:
            return True
        logger.warning("git_subcommand_required")
        return False

    if subcommand == "branch":
        for arg in command:
            if arg in ["-d", "-D", "--delete"]:
                logger.error(
                    f"SECURITY BLOCK: 'git branch {arg}' is strictly prohibited. "
                    "Branch delete operations are not allowed for security reasons."
                )
                return False
            if arg.startswith("-") and not arg.startswith("--"):
                if "d" in arg.lower() or "D" in arg:
                    logger.error(
                        f"SECURITY BLOCK: 'git branch {arg}' contains delete flag. "
                        "Branch delete operations are not allowed for security reasons."
                    )
                    return False

    dangerous_flags = [
        "--force",
        "-f",
        "--hard",
        "--delete",
        "-d",
        "-D",
        "--force-with-lease",
        "--no-verify",
        "--amend",
    ]
    for flag in dangerous_flags:
        if flag in command:
            logger.warning("dangerous_git_flag_not_allowed", flag=flag)
            return False

    if not _validate_git_push_syntax(command):
        return False

    if subcommand in GIT_WRITE_SUBCOMMANDS:
        logger.info("git_write_operation_detected", subcommand=subcommand)

    if subcommand == "config":
        write_flags = [
            "--global",
            "--system",
            "--local",
            "--worktree",
            "--add",
            "--unset",
            "--unset-all",
            "--rename-section",
            "--remove-section",
        ]
        for flag in command[2:]:
            if flag in write_flags:
                logger.warning("git_config_write_flag_not_allowed", flag=flag)
                return False

    if subcommand == "config" and not _validate_git_config_keys(command):
        return False

    if subcommand == "clone":
        flags_with_values = {
            "--depth",
            "--branch",
            "-b",
            "--origin",
            "-o",
            "--config",
            "-c",
            "--separate-git-dir",
            "--reference",
            "--reference-if-able",
            "--template",
            "--jobs",
            "-j",
            "--upload-pack",
            "-u",
        }

        repo_url = None
        skip_next = False

        for arg in command[2:]:
            if skip_next:
                skip_next = False
                continue

            if arg in flags_with_values:
                skip_next = True
                continue

            if arg.startswith("--") and "=" in arg:
                continue

            if arg.startswith("-"):
                continue

            repo_url = arg
            break

        if repo_url:
            if "github.com" in repo_url and not validate_github_organization(
                repo_url,
                allowed_github_orgs=settings.ALLOWED_GITHUB_ORGS,
                logger=logger,
            ):
                logger.warning("github_org_validation_failed", repo_url=repo_url)
                return False
            if not _validate_url(repo_url):
                logger.warning("url_validation_failed", repo_url=repo_url)
                return False

    return True


def _validate_gh_commands(  # noqa: PLR0911, PLR0912
    command_name: str,
    subcommand: str | None,
    command: list[str],
) -> bool:
    """Validate gh commands with strict security controls."""
    if command_name != "gh":
        return True

    if subcommand == "pr":
        for arg in command:
            if arg in ["close", "delete", "edit", "merge"]:
                if arg == "edit":
                    logger.error(
                        "SECURITY BLOCK: 'gh pr edit' is strictly prohibited. "
                        "Use the update_pull_request_description tool instead."
                    )
                else:
                    logger.error(
                        f"SECURITY BLOCK: 'gh pr {arg}' is strictly prohibited. "
                        "PR close and delete operations are not allowed for "
                        "security reasons."
                    )
                return False
            if arg.startswith("--state") and "closed" in arg:
                logger.error(
                    "security_block_attempting_to_close_pr_via_state_flag_is_proh"
                )
                return False
            if "--delete-branch" in arg:
                logger.error("security_block_delete_branch_flag_is_prohibited")
                return False

    if subcommand == "repo" and len(command) > GH_REPO_ACTION_INDEX:
        repo_action = command[GH_REPO_ACTION_INDEX]
        allowed_repo_actions = ["clone"]
        if repo_action not in allowed_repo_actions:
            logger.warning(
                f"Safety check failed: 'gh repo {repo_action}' is not allowed. "
                f"Only the following actions are permitted: {allowed_repo_actions}"
            )
            return False
        logger.debug("gh_repo_command_validation_passed", repo_action=repo_action)

    if subcommand == "project" and len(command) > GH_PROJECT_SUBCOMMAND_INDEX:
        project_action = command[GH_PROJECT_SUBCOMMAND_INDEX]
        if project_action not in GH_PROJECT_ALLOWED_SUBCOMMANDS:
            logger.warning(
                "gh_project_subcommand_not_allowed",
                project_action=project_action,
                allowed=sorted(GH_PROJECT_ALLOWED_SUBCOMMANDS),
            )
            return False
        logger.debug(
            "gh_project_command_validation_passed", project_action=project_action
        )

    return True


def _validate_uv_commands(
    command_name: str,
    subcommand: str | None,
    command: list[str],
    working_directory: str | None = None,
) -> bool:
    """Validate uv commands with strict security controls.

    `uv run <cmd>` executes an arbitrary wrapped command inside the project
    venv, which would otherwise bypass every other command's restrictions
    (rm -rf, git --force, gh pr close, sed --sandbox, etc.). The wrapped
    command is therefore re-validated through the full safety check.
    """
    if command_name != "uv":
        return True

    if subcommand == "run":
        run_idx = command.index("run")
        rest = command[run_idx + 1 :]
        start = next((i for i, arg in enumerate(rest) if not arg.startswith("-")), None)
        if start is None:
            logger.warning("uv_run_requires_a_command_to_execute")
            return False
        inner_command = rest[start:]
        if not is_command_safe(inner_command, working_directory=working_directory):
            logger.warning(
                "uv_run_wrapped_command_failed_security_validation",
                inner_command=sanitize_command_for_logging(inner_command),
            )
            return False

    return True


def _calculate_entropy(text: str) -> float:
    """Calculate Shannon entropy of a string."""
    if not text:
        return 0.0
    counter = Counter(text)
    length = len(text)
    entropy = 0.0
    for count in counter.values():
        p = count / length
        entropy -= p * math.log2(p)
    return entropy


def _scan_script_content(file_path: str, runtime: str) -> bool:  # noqa: PLR0911, PLR0912
    """Statically scan a script file for dangerous content."""
    logger.info("scanning_script", file_path=file_path)
    try:
        if not os.path.exists(file_path):
            logger.warning("script_scan_failed_file_not_found", file_path=file_path)
            return False

        file_size = os.path.getsize(file_path)
        if file_size > MAX_SCRIPT_SIZE_BYTES:
            logger.warning(
                "security_block_script_exceeds_max_size_limit",
                file_size=file_size,
                max_script_size_bytes=MAX_SCRIPT_SIZE_BYTES,
            )
            return False

        if file_size == 0:
            logger.warning("empty_script_file")
            return False

        with open(file_path, encoding="utf-8", errors="ignore") as f:
            content = f.read()

        entropy = _calculate_entropy(content)
        if entropy > MAX_STRING_ENTROPY:
            logger.warning(
                "security_block_high_entropy_detected_possible_packed_encrypt",
                content_entropy=round(entropy, 4),
            )
            return False

        lines = content.splitlines()
        for idx, line in enumerate(lines):
            if len(line) > MAX_LINE_LENGTH:
                logger.warning(
                    "security_block_line_exceeds_max_length_possible_minified_cod",
                    idx_1=idx + 1,
                    len=len(line),
                )
                return False

        for blocked_path in BLOCKED_PATHS:
            boundary_pattern = re.escape(blocked_path) + r'(?=[/\s\'"`?#]|$)'
            if re.search(boundary_pattern, content, re.MULTILINE):
                logger.warning(
                    "script_security_block_found_reference_to_blocked_path_in_scr",
                    blocked_path=blocked_path,
                )
                return False

        for pattern in DANGEROUS_CONTENT_PATTERNS["common"]:
            if re.search(pattern, content, re.IGNORECASE):
                logger.warning(
                    "script_security_block_found_suspicious_pattern_in_script",
                    pattern=pattern,
                )
                return False

        runtime_key = (
            "python" if "python" in runtime else "node" if "node" in runtime else None
        )
        if runtime_key:
            for pattern in DANGEROUS_CONTENT_PATTERNS[runtime_key]:
                if re.search(pattern, content, re.IGNORECASE):
                    logger.warning(
                        "dangerous_pattern", runtime_key=runtime_key, pattern=pattern
                    )
                    return False

        for idx, line in enumerate(lines):
            stripped_line = line.strip()
            if "awk" in stripped_line and "system" in stripped_line:
                logger.warning(
                    "security_block_potential_awk_system_injection_detected_on_li",
                    idx_1=idx + 1,
                    stripped_line=stripped_line[:50],
                )
                return False
            if "awk" in stripped_line and (
                "| sh" in stripped_line or "| bash" in stripped_line
            ):
                logger.warning(
                    "security_block_potential_awk_shell_piping_detected_on_line",
                    idx_1=idx + 1,
                )
                return False

        logger.debug("script_scan_passed_successfully")
        return True
    except Exception as exc:
        logger.error("error_scanning_script_content", error=exc)
        return False


def _validate_sed_commands(command_name: str, command: list[str]) -> bool:
    """Require sed sandboxing to prevent external command execution."""
    if command_name != "sed":
        return True
    if "--sandbox" not in command:
        logger.warning("security_check_failed_sed_command_must_include_sandbox_flag_")
        return False
    logger.debug("sed_command_validation_passed_sandbox_flag_present")
    return True


def _validate_interpreter_commands(  # noqa: PLR0911
    command_name: str,
    command: list[str],
    working_directory: str | None = None,
) -> bool:
    """Validate python/node commands to ensure they run only allowed scripts."""
    interpreters = ["python", "python3", "node"]
    if command_name not in interpreters:
        return True

    if len(command) < MIN_INTERPRETER_COMMAND_LENGTH:
        logger.warning("interactive_mode_not_allowed_for", command_name=command_name)
        return False

    # Narrow escape hatch: ``python -m pip …`` only (not arbitrary modules).
    if (
        command_name in {"python", "python3"}
        and len(command) >= 3
        and command[1] == "-m"
        and command[2] == "pip"
    ):
        return is_command_safe(
            ["pip", *command[3:]], working_directory=working_directory
        )

    blocked_flags = ["-c", "-e", "-m", "--eval", "--print", "-p"]
    for arg in command[1:]:
        if arg in blocked_flags:
            logger.warning(
                "inline_execution_flag_not_allowed_use_a_script_file_in_tmp", arg=arg
            )
            return False

    script_file = next((arg for arg in command[1:] if not arg.startswith("-")), None)
    if not script_file:
        logger.warning("no_script_file_provided_for", command_name=command_name)
        return False

    resolved_script = resolve_command_path(script_file, working_directory)
    if not validate_path(resolved_script):
        logger.warning(
            "script_path_validation_failed_for",
            command_name=command_name,
            script_file=script_file,
        )
        return False

    # npm local CLIs under node_modules/.bin are executor-hosted shims; scanning
    # them on the adk-web host fails (file not present / relative path) even when
    # the path is allowlisted. Trust path validation for those bins only —
    # agent-written scripts under /tmp still get content-scanned below.
    if _is_node_modules_bin(resolved_script):
        logger.debug(
            "skipping_script_scan_for_node_modules_bin",
            script_file=resolved_script,
        )
        return True

    # Scan ALL other interpreted scripts, not only those in /tmp.
    # Repository scripts are also scanned because the agent can request execution
    # of any path-validated file, including attacker-controlled content committed
    # to a cloned repository.
    if not _scan_script_content(resolved_script, command_name):
        # Executor-only ephemeral files may not exist on the validation host yet.
        if is_ephemeral_tooling_path(resolved_script) and not os.path.exists(
            resolved_script
        ):
            logger.debug(
                "skipping_script_scan_missing_ephemeral_file",
                script_file=resolved_script,
            )
            return True
        logger.warning(
            "script_content_validation_failed_for",
            command_name=command_name,
            script_file=script_file,
        )
        return False

    return True


def is_command_safe(  # noqa: PLR0911
    command: list[str],
    working_directory: str | None = None,
) -> bool:
    """Check if the given command is allowed by the allowed-path policy."""
    logger.debug(
        "checking_safety_of_command",
        sanitize_command_for_logging=sanitize_command_for_logging(command),
    )
    if not command:
        logger.warning("safety_check_failed_empty_command_list_provided")
        return False

    if working_directory and not validate_path(working_directory):
        logger.warning(
            "working_directory_failed_path_validation",
            working_directory=working_directory,
        )
        return False

    # Skip command[0] (the binary path, e.g. /usr/bin/node) — it is already
    # validated by SAFE_COMMANDS. Checking it against BLOCKED_PATHS would
    # incorrectly reject binaries that live under /usr/bin, /usr/local/bin, etc.
    for part in command[1:]:
        if part.startswith("-"):
            continue
        resolved = resolve_command_path(part, working_directory)
        # validate_path already permits session workspace and /tmp/testmu-*.
        if "/" in resolved and validate_path(resolved):
            continue
        for blocked in BLOCKED_PATHS:
            if (
                part == blocked
                or part.startswith(blocked + "/")
                or part.startswith(blocked + os.sep)
            ):
                logger.warning(
                    "command_part_validation_failed_contains_blocked_pattern",
                    part=part,
                    blocked=blocked,
                )
                return False

    command_name = command[0].split("/")[-1]
    if command_name not in SAFE_COMMANDS:
        logger.warning(
            "safety_check_failed_command_is_not_in_safe_commands",
            command_name=command_name,
        )
        return False

    allowed_subcommands = SAFE_COMMANDS[command_name]
    subcommand = next((part for part in command[1:] if not part.startswith("-")), None)
    # Only enforce the allowlist for commands whose entries are subcommands (e.g. git,
    # gh), not for commands whose entries are flags (e.g. grep, ls, cat).
    has_subcommands = allowed_subcommands and any(
        not s.startswith("-") for s in allowed_subcommands
    )
    if has_subcommands and subcommand and subcommand not in allowed_subcommands:
        logger.warning(
            "subcommand_is_not_allowed_for",
            subcommand=subcommand,
            command_name=command_name,
        )
        return False

    validations = [
        _validate_git_commands(command_name, subcommand, command),
        _validate_gh_commands(command_name, subcommand, command),
        _validate_uv_commands(command_name, subcommand, command, working_directory),
        _validate_dangerous_flags(command_name, command),
        _validate_file_paths(command_name, command, working_directory),
        _validate_sed_commands(command_name, command),
        _validate_interpreter_commands(command_name, command, working_directory),
    ]
    return all(validations)


_BASH_TAIL_PIPE_RE = re.compile(r"\s*\|\s*tail\s+-?\d+\s*$")
_BASH_STDERR_MERGE_RE = re.compile(r"\s*2>&1\s*")
_BASH_FORBIDDEN_SHELL_RE = re.compile(r"[;`$()]|\|\|")

_PLAYWRIGHT_NODE_SDK_NAMES = frozenset(
    {"playwright-node-sdk", "@lambdatest/playwright-node-sdk"}
)
_SDK_MISMATCH_MARKERS = (
    "cannot find module 'playwright'",
    'cannot find module "playwright"',
    "cannot find module '@playwright/test'",
    "playwright/lib/common/configloader.js",
    "playwright/lib/runner/projectutils.js",
    "lib/common/process.js",
    "does not match expected fork process path",
    "failed to resolve module: playwright/",
)


def prefer_local_playwright_node_sdk(command: list[str]) -> list[str]:
    """Rewrite global/npx SDK wrappers to the clone-local binary.

    Global ``npx playwright-node-sdk`` loads Playwright internals from
    ``/usr/lib/node_modules`` and breaks against the clone's Playwright.
    """
    if not command:
        return command
    basename = os.path.basename(command[0])
    if basename == "playwright-node-sdk" and command[0] != LOCAL_PLAYWRIGHT_NODE_SDK:
        return [LOCAL_PLAYWRIGHT_NODE_SDK, *command[1:]]
    if basename != "npx":
        return command
    i = 1
    while i < len(command) and command[i].startswith("-"):
        i += 1
    if i >= len(command) or command[i] not in _PLAYWRIGHT_NODE_SDK_NAMES:
        return command
    return [LOCAL_PLAYWRIGHT_NODE_SDK, *command[i + 1 :]]


def playwright_sdk_mismatch_error(stdout: str, stderr: str) -> str | None:
    """Return a fail-fast message when the SDK cannot load Playwright internals."""
    blob = f"{stdout}\n{stderr}".lower()
    if not any(marker in blob for marker in _SDK_MISMATCH_MARKERS):
        return None
    pin = PLAYWRIGHT_TEST_PIN
    return (
        "Error: playwright-node-sdk cannot load Playwright internals. "
        f"Pin the clone with `npm install --save-exact @playwright/test@{pin}` "
        f"then run `{LOCAL_PLAYWRIGHT_NODE_SDK} playwright test …`. "
        "Do not grep SDK helper.js or inspect node_modules/@lambdatest."
    )


_GIT_NOT_A_REPOSITORY_MARKER = "fatal: not a git repository"


def git_not_a_repository_error(command: list[str], stderr: str) -> str | None:
    """Return a targeted hint when ``git`` runs outside a clone.

    The executor session workspace root is not a git repository; clones live
    in child directories. When the agent points ``git`` at the wrong cwd the
    raw fatal error gives no direction, so steer it back to the clone path.
    """
    if not command or os.path.basename(command[0]) != "git":
        return None
    if _GIT_NOT_A_REPOSITORY_MARKER not in stderr.lower():
        return None
    return (
        "Error: git ran in a directory that is not a git repository. "
        "Pass the repository path returned by clone_repository as "
        "working_directory, or clone the repository first."
    )


def unwrap_bash_cd_command(command: list[str]) -> tuple[list[str], str | None]:
    """Rewrite ``bash -c 'cd DIR && CMD'`` into ``(CMD, DIR)``.

    ponytail: only a single ``cd && cmd`` chain with optional ``2>&1`` and
    trailing ``| tail -N`` — not a general shell escape hatch.
    """
    if (
        len(command) != 3
        or os.path.basename(command[0]) != "bash"
        or command[1] != "-c"
    ):
        return command, None

    script = command[2].strip()
    if not script.startswith("cd ") or "&&" not in script:
        return command, None
    if _BASH_FORBIDDEN_SHELL_RE.search(script):
        return command, None
    if "|" in script and _BASH_TAIL_PIPE_RE.search(script) is None:
        return command, None

    cd_part, rest = script.split("&&", 1)
    cd_part, rest = cd_part.strip(), rest.strip()
    if not cd_part.startswith("cd "):
        return command, None

    cd_target = cd_part[3:].strip().strip("'\"")
    rest = _BASH_TAIL_PIPE_RE.sub("", rest)
    rest = _BASH_STDERR_MERGE_RE.sub(" ", rest).strip()

    try:
        inner = shlex.split(rest)
    except ValueError:
        return command, None

    if not inner:
        return command, None

    inner = [arg for arg in inner if not _is_shell_redirect(arg)]
    if not is_command_safe(inner):
        return command, None
    return inner, cd_target


_BASH_CAT_HEREDOC_RE = re.compile(
    r"^cat\s+>\s+(?P<path>/[^\s>]+)\s+<<\s+['\"]?(?P<delim>[A-Za-z_][A-Za-z0-9_]*)['\"]?\s*"
    r"(?P<content>[\s\S]*?)"
    r"\s+(?P=delim)\s*$"
)


def parse_bash_cat_heredoc_write(command: list[str]) -> tuple[str, str] | None:
    """Parse ``bash -c 'cat > PATH << MARKER … MARKER'`` for ephemeral file writes."""
    if (
        len(command) != 3
        or os.path.basename(command[0]) != "bash"
        or command[1] != "-c"
    ):
        return None
    script = command[2].strip()
    if _BASH_FORBIDDEN_SHELL_RE.search(script):
        return None
    match = _BASH_CAT_HEREDOC_RE.match(script)
    if match is None:
        return None
    path = match.group("path").strip().strip("'\"")
    content = match.group("content")
    if not validate_path(path) or not is_ephemeral_tooling_path(path):
        return None
    return path, content


# ---------------------------------------------------------------------------
# Sandbox wrapping
# ---------------------------------------------------------------------------

_INTERPRETER_NAMES: frozenset[str] = frozenset(["python", "python3", "node", "nodejs"])


def _wrap_with_sandbox(command: list[str]) -> list[str]:
    """Wrap an interpreter command with firejail or nsjail when configured.

    Returns the original command unchanged if sandboxing is disabled or the
    interpreter is not in ``_INTERPRETER_NAMES``.

    The caller is responsible for verifying that the sandbox binary is present
    on the system.  If ``SANDBOX_INTERPRETER`` is set but the tool is not
    installed, the subprocess will fail with ``FileNotFoundError`` which
    ``run_command`` already handles.
    """
    if not command:
        return command

    cmd_name = os.path.basename(command[0])
    if cmd_name not in _INTERPRETER_NAMES:
        return command

    sandbox_mode = settings.SANDBOX_INTERPRETER.strip().lower()
    if not sandbox_mode:
        return command

    if sandbox_mode == "firejail":
        # --noprofile: don't load site profiles that may allow too much.
        # --noroot: prevent privilege escalation via setuid binaries.
        # --net=none: block all network access.
        # --read-only=/: whole filesystem read-only except /tmp and home.
        # --private-tmp: fresh, empty /tmp mount.
        sandboxed = [
            "firejail",
            "--noprofile",
            "--noroot",
            "--net=none",
            "--private-tmp",
            "--read-only=/",
            "--",
            *command,
        ]
        logger.info("sandbox_wrapping_with_firejail", cmd_name=cmd_name)
        return sandboxed

    if sandbox_mode == "nsjail":
        sandboxed = [
            "nsjail",
            "--mode",
            "o",
            "--chroot",
            "/",
            "--bindmount_ro",
            "/usr",
            "--bindmount_ro",
            "/lib",
            "--bindmount_ro",
            "/lib64",
            "--rlimit_as",
            "512",
            "--time_limit",
            "120",
            "--disable_proc",
            "--",
            *command,
        ]
        logger.info("sandbox_wrapping_with_nsjail", cmd_name=cmd_name)
        return sandboxed

    logger.warning(
        "sandbox_unknown_sandbox_interpreter_value_skipping_sandbox",
        sandbox_mode=sandbox_mode,
    )
    return command
