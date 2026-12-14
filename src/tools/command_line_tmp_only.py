"""Shared command-line execution tool for /tmp-only agents.

Commands run inside the code-executor container via this module — never as a
local subprocess of the conductor-server process — so agent-driven shell access
stays confined to the isolated per-session workspace.
"""

import os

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
from src.utils.command_line_allowed_paths import git_not_a_repository_error
from src.utils.command_line_tmp_only import is_command_safe, validate_path
from src.utils.session_workspace import current_session_name

logger = get_logger(__name__)


def run_command(
    command: list[str],
    working_directory: str | None = None,
    input_text: str | None = None,
) -> str:
    """Run a command after /tmp-only validation, inside the code-executor container."""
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

    if not is_command_safe(command):
        logger.error(
            "security_check_failed_for_command", sanitized_command=sanitized_command
        )
        return "Error: Command is not allowed or failed security validation."

    if not settings.CODE_EXECUTOR_URL:
        logger.error("code_executor_url_not_configured")
        return "Error: CODE_EXECUTOR_URL is not configured."

    session_name = current_session_name()
    if session_name is None:
        logger.error("code_executor_no_session_workspace_bound")
        return "Error: No session workspace is bound for this request."

    logger.info("executing_safe_command", sanitized_command=sanitized_command)
    command_timeout, httpx_timeout = resolve_executor_timeouts(command)
    try:
        stdout, stderr, returncode = run_executor_command(
            session_name=session_name,
            command=command,
            working_directory=working_directory,
            env_vars={},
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


def run_command_blocking(
    command: list[str],
    working_directory: str | None = None,
    input_text: str | None = None,
) -> str:
    """Backward-compatible alias; ``run_command`` is synchronous now."""
    return run_command(command, working_directory, input_text)
