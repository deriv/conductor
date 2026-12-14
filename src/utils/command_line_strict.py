"""Shared strict command-line validation helpers."""

import math
import os
import re
import tempfile
from collections import Counter
from urllib.parse import urlparse

from src.config.settings import settings
from src.logging import get_logger
from src.logging.sanitizer import sanitize_command_for_logging
from src.utils.command_line_constants import (
    BLOCKED_PATHS,
    BLOCKED_SEQUENCES,
    DANGEROUS_CONTENT_PATTERNS,
    GH_REPO_ACTION_INDEX,
    GIT_WRITE_SUBCOMMANDS,
    MAX_LINE_LENGTH,
    MAX_SCRIPT_SIZE_BYTES,
    MAX_STRING_ENTROPY,
    MIN_INTERPRETER_COMMAND_LENGTH,
    SAFE_COMMANDS,
    SHELL_METACHARACTERS,
    is_filesystem_root_path,
    resolve_command_path,
)
from src.utils.git_command_safety import (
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
    """Validate filesystem path against the strict reviewer policy."""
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
            return False

        # When a per-session executor workspace is bound, it is the *only*
        # allowed root — every reviewer-agent command runs inside the
        # code-executor container, confined to its own session directory.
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
            logger.warning(
                "path_outside_session_workspace", real_path=real_path, ws_real=ws_real
            )
            return False

        is_allowed = False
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
        "rm": ["-rf", "-fr", "--recursive", "--force"],
        "rmdir": ["-rf", "-fr", "--recursive", "--force"],
        "find": ["-exec", "-execdir", "-delete", "-ok"],
        "sed": ["-i", "--in-place"],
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

    return True


def _is_shell_redirect(arg: str) -> bool:
    """Check if an argument is a shell redirect token (e.g. 2>/dev/null, >/dev/null)."""
    return bool(re.match(r"^\d*>{1,2}|^&>|^>&", arg))


def _validate_file_paths(
    command_name: str,
    command: list[str],
    working_directory: str | None = None,
) -> bool:
    """Validate file path arguments for commands that operate on paths."""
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

    for arg in command[1:]:
        if arg.startswith("-"):
            continue

        # Shell redirect tokens (e.g. 2>/dev/null) are not file paths.
        if _is_shell_redirect(arg):
            continue

        if is_filesystem_root_path(arg):
            logger.warning(
                "filesystem_root_search_blocked", command_name=command_name, arg=arg
            )
            return False

        # grep/rg/ag: non-absolute args are search patterns, not file paths.
        # Only validate absolute path arguments for these commands.
        if command_name in ["grep", "rg", "ag"] and not arg.startswith("/"):
            continue

        path_arg = resolve_command_path(arg, working_directory)

        # find: non-absolute args may be relative directory paths.
        if command_name == "find" and not path_arg.startswith("/"):
            if "/" in path_arg and not validate_path(path_arg):
                logger.warning("invalid_path_in", command_name=command_name, arg=arg)
                return False
            continue

        if "/" in path_arg or path_arg in [".", ".."]:
            if not validate_path(path_arg):
                logger.warning(
                    "path_validation_failed_for", command_name=command_name, arg=arg
                )
                return False

    return True


_GIT_CONFIG_KEY_RE = re.compile(r"^[A-Za-z0-9_-]+\.[A-Za-z0-9_.:/-]+$")


def _validate_git_config_subcommand(command: list[str]) -> bool:
    """Reject git config mutations that break hub CI auth or use invalid keys."""
    flags_with_values = {
        "--file",
        "-f",
        "--blob",
        "--replace-all",
        "--worktree",
        "--value",
    }
    positional: list[str] = []
    skip_next = False
    for arg in command[2:]:
        if skip_next:
            skip_next = False
            continue
        if arg in flags_with_values:
            skip_next = True
            continue
        if arg.startswith("-"):
            continue
        positional.append(arg)

    if not positional:
        return True

    key = positional[0]
    key_lower = key.lower()

    if "--unset" in command or "--unset-all" in command:
        if "extraheader" in key_lower or "github.com" in key_lower:
            logger.warning("git_config_unset_github_auth_blocked", key=key)
            return False

    if not _GIT_CONFIG_KEY_RE.match(key):
        logger.warning("git_config_key_must_be_section_dot_name", key=key)
        return False

    # A git config key that makes git run a command, or that repoints a remote,
    # turns an allow-listed `git push`/`git fetch` into arbitrary execution or
    # into handing the GitHub App installation token to another host.
    # `url.<base>.insteadOf` is the sharpest: it silently rewrites github.com
    # remotes, and GIT_ASKPASS then authenticates to the attacker's server.
    # Reads (`git config <key>`, `git config --get <key>`) stay allowed.
    if is_git_config_write(command) and is_blocked_git_config_key(key):
        logger.warning("git_config_key_blocked", key=key)
        return False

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

    if not subcommand:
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

    if not _shared_git_guards(command):
        return False

    if not _validate_git_push_syntax(command):
        return False

    if subcommand in GIT_WRITE_SUBCOMMANDS:
        logger.info("git_write_operation_detected", subcommand=subcommand)

    if subcommand == "config" and not _validate_git_config_subcommand(command):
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

            if not arg.startswith("-"):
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

    return True


def _validate_uv_commands(
    command_name: str,
    subcommand: str | None,
    command: list[str],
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
        if not is_command_safe(inner_command):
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


def _validate_interpreter_commands(command_name: str, command: list[str]) -> bool:  # noqa: PLR0911
    """Validate python/node commands to ensure they run only allowed scripts."""
    interpreters = ["python", "python3", "node"]
    if command_name not in interpreters:
        return True

    if len(command) < MIN_INTERPRETER_COMMAND_LENGTH:
        logger.warning("interactive_mode_not_allowed_for", command_name=command_name)
        return False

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

    if not validate_path(script_file):
        logger.warning(
            "script_path_validation_failed_for",
            command_name=command_name,
            script_file=script_file,
        )
        return False

    # Content scanning guards against agent-generated payloads written to /tmp.
    # Pre-committed repository scripts that passed path validation are trusted
    # and must not be scanned (they legitimately use require(), process, etc.).
    abs_script = os.path.realpath(os.path.abspath(script_file))
    abs_script = abs_script.removeprefix("/private").removeprefix(
        "/System/Volumes/Data"
    )
    temp_real = (
        os.path.realpath(tempfile.gettempdir())
        .removeprefix("/private")
        .removeprefix("/System/Volumes/Data")
    )
    is_temp_script = abs_script == temp_real or abs_script.startswith(temp_real + "/")
    if is_temp_script and not _scan_script_content(script_file, command_name):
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
    """Check if the given command is allowed by the strict reviewer policy."""
    logger.debug(
        "checking_safety_of_command",
        sanitize_command_for_logging=sanitize_command_for_logging(command),
    )
    if not command:
        logger.warning("safety_check_failed_empty_command_list_provided")
        return False

    for part in command:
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
        _validate_uv_commands(command_name, subcommand, command),
        _validate_dangerous_flags(command_name, command),
        _validate_file_paths(command_name, command, working_directory),
        _validate_sed_commands(command_name, command),
        _validate_interpreter_commands(command_name, command),
    ]
    return all(validations)
