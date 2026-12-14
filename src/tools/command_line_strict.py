"""Shared strict command-line execution tool.

Reviewer agents (Code Reviewer, DB Reviewer, Security Reviewer) run every
command inside the code-executor container via this module so cloned
repositories and ``git``/``gh`` invocations stay confined to the isolated
per-session workspace. There is no host-subprocess fallback.
"""

import os
import re

import httpx

from src.config.settings import settings
from src.logging import get_logger
from src.logging.sanitizer import sanitize_command_for_logging
from src.tools.command_line_cwd import repository_working_directory_error
from src.tools.executor_client import (
    format_failed_command_output,
    resolve_executor_timeouts,
    run_executor_command,
)
from src.utils.command_line_allowed_paths import (
    git_not_a_repository_error,
    unwrap_bash_cd_command,
)
from src.utils.command_line_strict import is_command_safe, validate_path
from src.utils.session_workspace import current_session_name
from src.utils.subprocess_env import (
    env_var_rejection_message,
    first_rejected_env_var,
)

logger = get_logger(__name__)

_REDIRECT_RE = re.compile(r"^\d*>{1,2}|^&>|^>&")


def _strip_shell_redirects(command: list[str]) -> list[str]:
    """Remove shell redirect tokens from a command list.

    Tokens like ``2>/dev/null`` or ``>/dev/null`` are shell features that
    subprocess.run does not interpret when shell=False.  They must be removed
    before both security validation and execution.
    """
    return [arg for arg in command if not _REDIRECT_RE.match(arg)]


def _format_result(
    command: list[str],
    sanitized_command: str,
    stdout: str,
    stderr: str,
    returncode: int,
) -> str:
    cmd_name = os.path.basename(command[0])
    if cmd_name in ("grep", "rg") and returncode == 1:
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

    logger.error(
        "command_failed_return_code_nstderr",
        sanitized_command=sanitized_command,
        returncode=returncode,
        stderr=stderr,
        stdout=stdout,
    )
    git_hint = git_not_a_repository_error(command, stderr)
    if git_hint:
        return git_hint
    return format_failed_command_output(returncode, stdout, stderr)


def run_command(
    command: list[str],
    working_directory: str | None = None,
    input_text: str | None = None,
    env_vars: dict[str, str] | None = None,
) -> str:
    """Run a command after strict validation.

    Uses the code-executor service on conductor-server (Slack and hub CI jobs).

    Args:
        command: Command and arguments as a list (no shell interpretation).
        working_directory: Optional directory to run the command in.
        input_text: Optional text piped to stdin.
        env_vars: Optional mapping of environment variable names to values that
            are injected into the subprocess environment.  These are merged on
            top of the executor container's (or host's) own environment (PATH
            etc.) so existing variables remain intact.  Variable names must be
            alphanumeric + underscores only.

    """
    if not isinstance(command, list) or not all(isinstance(c, str) for c in command):
        logger.error("invalid_command_type_expected_list_of_strings")
        return "Error: 'command' must be a list of strings, e.g. ['git', 'status']."

    command = _strip_shell_redirects(command)
    command, bash_cd = unwrap_bash_cd_command(command)
    if bash_cd and not working_directory:
        working_directory = bash_cd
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

    # Allow-list the environment too: an allow-listed binary plus a hostile
    # variable (GIT_CONFIG_*, NODE_OPTIONS, LD_PRELOAD, …) is arbitrary
    # execution. See src/utils/subprocess_env.py.
    rejected_env_var = first_rejected_env_var(env_vars)
    if rejected_env_var is not None:
        logger.error("env_var_not_allowed_rejected", name=rejected_env_var)
        return env_var_rejection_message(rejected_env_var)

    session_name = current_session_name()
    if session_name is None:
        logger.error("code_executor_no_session_workspace_bound")
        return "Error: No session workspace is bound for this request."

    extra = f" with {len(env_vars)} extra env var(s)" if env_vars else ""
    logger.info(
        "executing_safe_command", sanitized_command=sanitized_command, extra=extra
    )

    if not settings.CODE_EXECUTOR_URL:
        logger.error("code_executor_url_not_configured")
        return "Error: CODE_EXECUTOR_URL is not configured."

    try:
        command_timeout, httpx_timeout = resolve_executor_timeouts(command)
        stdout, stderr, returncode = run_executor_command(
            session_name=session_name,
            command=command,
            working_directory=working_directory,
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

    return _format_result(command, sanitized_command, stdout, stderr, returncode)


def run_command_blocking(
    command: list[str],
    working_directory: str | None = None,
    input_text: str | None = None,
    env_vars: dict[str, str] | None = None,
) -> str:
    """Backward-compatible alias; ``run_command`` is synchronous now."""
    return run_command(command, working_directory, input_text, env_vars)
