"""Shared command-line execution tools for allowed-path agents.

Production write agents route shell commands through the code-executor service.
Hub CI workflows rebind ``run_command`` to ``command_line_strict`` via
``src.utils.ci_shell_routing``.
"""

import os
import re
from collections.abc import Callable

import httpx

from src.config.settings import settings
from src.logging import get_logger
from src.logging.sanitizer import sanitize_command_for_logging
from src.tools.authz import AgentAuthorizationError, check_write_access
from src.tools.command_line_cwd import repository_working_directory_error
from src.tools.executor_client import (
    call_executor_file_op,
    format_failed_command_output,
    resolve_executor_timeouts,
    run_executor_command,
)
from src.utils.ci_shell_routing import apply_ci_shell_routing
from src.utils.command_line_allowed_paths import (
    git_not_a_repository_error,
    is_command_safe,
    parse_bash_cat_heredoc_write,
    playwright_sdk_mismatch_error,
    prefer_local_playwright_node_sdk,
    unwrap_bash_cd_command,
    validate_path,
)
from src.utils.command_line_constants import is_write_command
from src.utils.ephemeral_tooling_paths import (
    remap_command_paths_for_executor,
    resolve_executor_hosted_path,
)
from src.utils.session_workspace import current_session_name, current_session_workspace
from src.utils.subprocess_env import (
    env_var_rejection_message,
    first_rejected_env_var,
)

logger = get_logger(__name__)

_REDIRECT_RE = re.compile(r"^\d*>{1,2}|^&>|^>&")


_SECRET_SUFFIXES = (
    "_TOKEN",
    "_KEY",
    "_SECRET",
    "_PASSWORD",
    "_PASS",
    "_APIKEY",
    "_API_KEY",
    "_AUTH",
    "_CREDENTIAL",
    "_CREDENTIALS",
    "_PRIVATE",
    "_CERT",
)

_SECRET_PREFIXES = ("OPENAI_", "SLACK_", "CF_ACCESS_", "SUPABASE_", "OKTA_")

# HyperExecute CLI / Playwright hub setup in ephemeral layout workspaces needs
# these on the code-executor subprocess even though *_KEY matches the secret suffix.
# TEST_PASSWORD / MAILISK_API_KEY are test credentials for ephemeral previews that
# product repos deliberately provide to their Playwright suites (see
# discovery_agent/tools/playwright.py:_build_ci_env).
_ALLOWED_SUBPROCESS_SECRET_ENV_VARS = frozenset(
    {
        "TESTMU_USERNAME",
        "TESTMU_ACCESS_KEY",
        "TEST_PASSWORD",
        "MAILISK_API_KEY",
    }
)


def _is_secret_env_var_name(name: str) -> bool:
    """Return True if *name* looks like a secret variable name."""
    upper = name.upper()
    if upper in _ALLOWED_SUBPROCESS_SECRET_ENV_VARS:
        return False
    return any(upper.endswith(s) for s in _SECRET_SUFFIXES) or any(
        upper.startswith(p) for p in _SECRET_PREFIXES
    )


def _strip_shell_redirects(command: list[str]) -> list[str]:
    """Remove shell redirect tokens from a command list.

    Tokens like ``2>/dev/null`` or ``>/dev/null`` are shell features that
    subprocess.run does not interpret when shell=False.  They must be removed
    before both security validation and execution.
    """
    return [arg for arg in command if not _REDIRECT_RE.match(arg)]


def _try_bash_cat_heredoc_write(command: list[str]) -> str | None:
    """Write ephemeral scaffold files from ``bash -c 'cat > … << …'`` without shell."""
    parsed = parse_bash_cat_heredoc_write(command)
    if parsed is None:
        return None
    file_path, content = parsed
    session_name = current_session_name()
    if session_name is None:
        return "Error: No session workspace is bound for this request."
    if not settings.CODE_EXECUTOR_URL:
        return "Error: CODE_EXECUTOR_URL is not configured."
    _, executor_path = resolve_executor_hosted_path(file_path)
    result = call_executor_file_op(
        "write",
        {
            "session_name": session_name,
            "path": executor_path,
            "content": content,
        },
    )
    if result.get("error"):
        return f"Error: {result['error']}"
    return f"Wrote {file_path}"


def run_command(
    command: list[str],
    working_directory: str | None = None,
    input_text: str | None = None,
    env_vars: dict[str, str] | None = None,
    expect_failure: bool = False,
) -> str:
    """Run a command after allowed-path validation.

    Args:
        command: Command and arguments as a list (no shell interpretation).
        working_directory: Optional directory to run the command in.
        input_text: Optional text piped to stdin.
        env_vars: Optional mapping of environment variable names to values that
            are injected into the subprocess environment.  These are merged on
            top of the current process environment so existing variables (PATH
            etc.) remain intact.  Use this to pass secrets such as API keys
            without placing them in the command list or in shell arguments.
            Variable names must be alphanumeric + underscores only.
        expect_failure: True for probe-style commands whose non-zero exit is a
            normal, handled outcome (e.g. checking whether a git ref exists).
            Failure is then logged at INFO instead of ERROR so routine probes
            do not page as command_failed errors.

    Returns:
        The command's stdout on success.  On failure, an error string
        describing what went wrong (invalid path, security check failure,
        non-zero exit code, timeout, or command not found).

    """
    if not isinstance(command, list) or not all(isinstance(c, str) for c in command):
        logger.error("invalid_command_type_expected_list_of_strings")
        return "Error: 'command' must be a list of strings, e.g. ['git', 'status']."

    command = _strip_shell_redirects(command)
    heredoc_result = _try_bash_cat_heredoc_write(command)
    if heredoc_result is not None:
        return heredoc_result
    command, bash_cd = unwrap_bash_cd_command(command)
    if bash_cd and not working_directory:
        working_directory = bash_cd
    command = prefer_local_playwright_node_sdk(command)
    cwd_error = repository_working_directory_error(command, working_directory)
    if cwd_error:
        logger.warning(
            "repository_working_directory_required",
            sanitized_command=sanitize_command_for_logging(command),
        )
        return cwd_error
    sanitized_command = sanitize_command_for_logging(command)
    logger.info(
        "received_request_to_run_command_in_wd",
        sanitized_command=sanitized_command,
        working_directory=working_directory,
    )

    # Gate write-capable commands on the caller's access level.
    if is_write_command(command):
        paths: list[str] = []
        if working_directory:
            paths.append(working_directory)
        else:
            ws_root = current_session_workspace()
            if ws_root:
                paths.append(ws_root)
        try:
            check_write_access(
                tool_name=f"run_command({command[0]})",
                paths=paths or None,
            )
        except AgentAuthorizationError as exc:
            logger.warning("run_command_write_access_denied", error=exc)
            return f"Error: {exc}"

    if working_directory and not validate_path(working_directory):
        logger.error(
            "security_check_failed_invalid_working_directory",
            working_directory=working_directory,
        )
        return f"Error: Working directory '{working_directory}' is not allowed."

    if not is_command_safe(command, working_directory=working_directory):
        logger.error(
            "security_check_failed_for_command", sanitized_command=sanitized_command
        )
        return "Error: Command is not allowed or failed security validation."

    # Allow-list the environment. An allow-listed binary plus a hostile variable
    # (GIT_CONFIG_*, NODE_OPTIONS, LD_PRELOAD, …) is arbitrary execution, so the
    # name allow-list in src/utils/subprocess_env.py is part of the command gate.
    rejected_env_var = first_rejected_env_var(env_vars)
    if rejected_env_var is not None:
        logger.error("env_var_not_allowed_rejected", name=rejected_env_var)
        return env_var_rejection_message(rejected_env_var)

    # Kept as a second gate: a name on the allow-list must still not look like a
    # production secret (the allow-list carries a few deliberate test credentials).
    if env_vars:
        for name in env_vars:
            if _is_secret_env_var_name(name):
                logger.error("secret_env_var_name_rejected", name=name)
                return (
                    f"Error: Environment variable '{name}' looks like a secret and "
                    "cannot be passed to subprocesses."
                )

    extra = f" with {len(env_vars)} extra env var(s)" if env_vars else ""
    original_cmd_name = os.path.basename(command[0]) if command else ""

    if not settings.CODE_EXECUTOR_URL:
        logger.error("code_executor_url_not_configured")
        return "Error: CODE_EXECUTOR_URL is not configured."

    session_name = current_session_name()
    if session_name is None:
        logger.error("code_executor_no_session_workspace_bound")
        return "Error: No session workspace is bound for this request."

    logger.info(
        "executing_safe_command", sanitized_command=sanitized_command, extra=extra
    )
    executor_cwd = working_directory
    if working_directory:
        _, executor_cwd = resolve_executor_hosted_path(working_directory)
    executor_command = remap_command_paths_for_executor(command)
    command_timeout, httpx_timeout = resolve_executor_timeouts(executor_command)
    try:
        stdout, stderr, returncode = run_executor_command(
            session_name=session_name,
            command=executor_command,
            working_directory=executor_cwd,
            env_vars=env_vars or {},
            input_text=input_text,
            timeout=httpx_timeout,
            command_timeout=command_timeout,
        )
    except httpx.TimeoutException:
        logger.error("command_timeout", sanitized_command=sanitized_command)
        return f"Command timed out after {command_timeout} seconds"
    except Exception as exc:  # noqa: BLE001
        logger.error("executor_service_error", error=str(exc))
        return f"Error: Executor service error: {exc}"

    if original_cmd_name in ("grep", "rg") and returncode == 1:
        logger.info(
            "command_completed_no_matches_found_exit_code_1",
            sanitized_command=sanitized_command,
        )
        return stdout if stdout else "No matches found"

    if returncode == 0:
        logger.info(
            "command_successful_return_code",
            sanitized_command=sanitized_command,
            returncode=returncode,
        )
        return stdout

    if expect_failure:
        logger.info(
            "command_failed_return_code_nstderr_expected",
            sanitized_command=sanitized_command,
            returncode=returncode,
            stderr=stderr,
            stdout=stdout,
        )
    else:
        logger.error(
            "command_failed_return_code_nstderr",
            sanitized_command=sanitized_command,
            returncode=returncode,
            stderr=stderr,
            stdout=stdout,
        )
    mismatch = playwright_sdk_mismatch_error(stdout, stderr)
    if mismatch:
        return mismatch
    git_hint = git_not_a_repository_error(command, stderr)
    if git_hint:
        return git_hint
    return format_failed_command_output(returncode, stdout, stderr)


def run_command_blocking(
    command: list[str],
    working_directory: str | None = None,
    input_text: str | None = None,
    env_vars: dict[str, str] | None = None,
    expect_failure: bool = False,
) -> str:
    """Backward-compatible alias; ``run_command`` is synchronous now."""
    return run_command(command, working_directory, input_text, env_vars, expect_failure)


# Every early-return string above starts with one of these — callers must
# check all of them, not just "Command failed"/"Command not found:", or a
# denied/mis-configured/timed-out request (e.g. no session workspace bound)
# gets silently treated as a successful, empty result.
_FAILURE_PREFIXES = (
    "Error:",
    "Command failed",
    "Command not found:",
    "Command timed out",
)


def command_failed(output: str) -> bool:
    """Return True when *output* is one of run_command's failure-signal strings."""
    # ponytail: non-str (un-awaited coroutine) is a caller bug; treat as failure
    # so clone/git helpers don't AttributeError.
    if not isinstance(output, str):
        return True
    return output.startswith(_FAILURE_PREFIXES)


def _parse_gh_pr_create_args(command: list[str]) -> dict[str, str | None]:
    """Parse arguments from a `gh pr create` command."""
    args: dict[str, str | None] = {
        "repository": None,
        "base": None,
        "head": None,
        "title": None,
        "body": None,
    }

    i = 0
    while i < len(command):
        if command[i] == "--repo" and i + 1 < len(command):
            args["repository"] = command[i + 1]
            i += 2
        elif command[i] == "--base" and i + 1 < len(command):
            args["base"] = command[i + 1]
            i += 2
        elif command[i] == "--head" and i + 1 < len(command):
            args["head"] = command[i + 1]
            i += 2
        elif command[i] == "--title" and i + 1 < len(command):
            args["title"] = command[i + 1]
            i += 2
        elif command[i] == "--body" and i + 1 < len(command):
            args["body"] = command[i + 1]
            i += 2
        elif command[i] == "--body-file" and i + 1 < len(command):
            body_file = command[i + 1]
            try:
                with open(body_file, encoding="utf-8") as f:
                    args["body"] = f.read()
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "could_not_read_body_file", body_file=body_file, error=exc
                )
            i += 2
        else:
            i += 1

    return args


def _parse_gh_pr_edit_args(command: list[str]) -> dict[str, str | int | None]:
    """Parse arguments from a `gh pr edit` command."""
    args: dict[str, str | int | None] = {
        "repository": None,
        "pr_number": None,
        "body": None,
    }

    i = 0
    while i < len(command):
        if command[i] == "--repo" and i + 1 < len(command):
            args["repository"] = command[i + 1]
            i += 2
        elif command[i] == "--body" and i + 1 < len(command):
            args["body"] = command[i + 1]
            i += 2
        elif command[i] == "--body-file" and i + 1 < len(command):
            body_file = command[i + 1]
            try:
                with open(body_file, encoding="utf-8") as f:
                    args["body"] = f.read()
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "could_not_read_body_file", body_file=body_file, error=exc
                )
            i += 2
        elif command[i] in {"--title", "--add-assignee", "--remove-assignee"} and (
            i + 1 < len(command)
        ):
            # Skip unsupported flag values; body updates are the only redirect.
            i += 2
        elif not command[i].startswith("-") and args["pr_number"] is None:
            token = command[i]
            if token.isdigit():
                args["pr_number"] = int(token)
            elif "/pull/" in token:
                try:
                    # https://github.com/owner/repo/pull/85
                    parts = token.rstrip("/").split("/")
                    pr_idx = parts.index("pull")
                    args["pr_number"] = int(parts[pr_idx + 1])
                    if args["repository"] is None and "github.com" in parts:
                        gh_idx = parts.index("github.com")
                        args["repository"] = f"{parts[gh_idx + 1]}/{parts[gh_idx + 2]}"
                except (ValueError, IndexError):
                    logger.warning("could_not_parse_pr_edit_url", token=token)
            i += 1
        else:
            i += 1

    return args


def create_run_command_with_pr_redirect(
    create_pull_request_fn: Callable[..., str],
    update_pull_request_description_fn: Callable[..., str] | None = None,
) -> Callable[[list[str], str | None, str | None, dict[str, str] | None], str]:
    """Create a `run_command` tool that redirects PR write CLIs to ADK tools.

    ``gh pr create`` → ``create_pull_request``.
    ``gh pr edit`` → ``update_pull_request_description`` (when provided).
    """
    apply_ci_shell_routing()

    def run_command_with_pr_redirect(
        command: list[str],
        working_directory: str | None = None,
        input_text: str | None = None,
        env_vars: dict[str, str] | None = None,
    ) -> str:
        sanitized_command = sanitize_command_for_logging(command)
        logger.info(
            "received_request_to_run_command_in_wd",
            sanitized_command=sanitized_command,
            working_directory=working_directory,
        )

        if (
            len(command) >= 3
            and command[0] == "gh"
            and command[1] == "pr"
            and command[2] == "create"
        ):
            logger.info("detected_gh_pr_create_command_redirecting_to_create_pull_req")
            parsed_args = _parse_gh_pr_create_args(command)

            if not parsed_args["repository"]:
                return "Error: 'gh pr create' requires --repo argument. Use the create_pull_request tool instead with repository, base, head, title, and body parameters."
            if not parsed_args["head"]:
                return "Error: 'gh pr create' requires --head argument. Use the create_pull_request tool instead with repository, base, head, title, and body parameters."
            if not parsed_args["title"]:
                return "Error: 'gh pr create' requires --title argument. Use the create_pull_request tool instead with repository, base, head, title, and body parameters."

            try:
                result = create_pull_request_fn(
                    repository=parsed_args["repository"],
                    base=parsed_args["base"] or "",
                    head=parsed_args["head"],
                    title=parsed_args["title"],
                    body=parsed_args["body"] or "",
                )
                logger.info(
                    "successfully_redirected_gh_pr_create_to_create_pull_request_"
                )
                return result
            except Exception as exc:  # noqa: BLE001
                logger.error("error_calling_create_pull_request", error=exc)
                return (
                    "Error: Failed to create pull request via create_pull_request tool: "
                    f"{exc}"
                )

        if (
            len(command) >= 3
            and command[0] == "gh"
            and command[1] == "pr"
            and command[2] == "edit"
        ):
            if update_pull_request_description_fn is None:
                return (
                    "Error: 'gh pr edit' is blocked. Use the "
                    "update_pull_request_description tool with repository, "
                    "pr_number, and body parameters instead."
                )

            logger.info(
                "detected_gh_pr_edit_command_redirecting_to_update_pull_request_"
                "description"
            )
            parsed_args = _parse_gh_pr_edit_args(command)
            repository = parsed_args["repository"]
            pr_number = parsed_args["pr_number"]
            body = parsed_args["body"]

            if not isinstance(repository, str) or not repository:
                return (
                    "Error: 'gh pr edit' requires --repo argument (or a PR URL). "
                    "Use the update_pull_request_description tool instead with "
                    "repository, pr_number, and body parameters."
                )
            if not isinstance(pr_number, int):
                return (
                    "Error: 'gh pr edit' requires a pull request number. "
                    "Use the update_pull_request_description tool instead with "
                    "repository, pr_number, and body parameters."
                )
            if not isinstance(body, str) or not body.strip():
                return (
                    "Error: 'gh pr edit' requires --body or --body-file. "
                    "Use the update_pull_request_description tool instead with "
                    "repository, pr_number, and body parameters."
                )

            try:
                result = update_pull_request_description_fn(
                    repository=repository,
                    pr_number=pr_number,
                    body=body,
                )
                logger.info(
                    "successfully_redirected_gh_pr_edit_to_update_pull_request_"
                    "description"
                )
                return result
            except Exception as exc:  # noqa: BLE001
                logger.error("error_calling_update_pull_request_description", error=exc)
                return (
                    "Error: Failed to update pull request description via "
                    f"update_pull_request_description tool: {exc}"
                )

        return run_command(
            command,
            working_directory=working_directory,
            input_text=input_text,
            env_vars=env_vars,
        )

    run_command_with_pr_redirect.__name__ = "run_command"
    run_command_with_pr_redirect.__doc__ = run_command.__doc__
    return run_command_with_pr_redirect
