"""Long-lived background processes inside the code-executor container.

``run_command`` (``command_line_allowed_paths.py``) waits for the subprocess
to finish with a hard timeout, so it cannot host a server that stays up
between tool calls (e.g. a dev server the Spec-based Coder agent starts so
``browser_tool`` has something to look at). These tools start/check/stop a
detached process on the code-executor service instead, reusing the exact same
safety gates (``is_command_safe``, ``validate_path``, ``check_write_access``)
so this cannot be used to bypass the ``SAFE_COMMANDS`` allowlist or
write-access policy that ``run_command`` enforces.

``browser_tool`` runs against the shared browser service (``BROWSER_SERVER_URL``
/ openclaw-browser), a different pod/container than code-executor. It reaches
a process started here at ``http://code-executor:<port>`` — not
``localhost:<port>`` — so the process must bind ``0.0.0.0`` and listen on a
port in 8000-8010 (the only ports the code-executor Service forwards) to be
reachable.
"""

from __future__ import annotations

import re

from src.logging import get_logger
from src.logging.sanitizer import sanitize_command_for_logging
from src.tools.authz import AgentAuthorizationError, check_write_access
from src.tools.command_line_allowed_paths import _is_secret_env_var_name
from src.tools.executor_client import call_executor_process_op
from src.utils.command_line_allowed_paths import is_command_safe, validate_path
from src.utils.command_line_constants import is_write_command
from src.utils.ephemeral_tooling_paths import (
    remap_command_paths_for_executor,
    resolve_executor_hosted_path,
)
from src.utils.session_workspace import current_session_name, current_session_workspace

logger = get_logger(__name__)

_DEFAULT_NAME = "dev-server"
_BROWSER_URL_REMINDER = (
    "Once it is ready, browse it with browser_tool at http://code-executor:<port> "
    "— NOT http://localhost:<port>. browser_tool runs in a different "
    "container/pod than this process, so 'localhost' there means the browser "
    "container itself, not this one. The port must be in 8000-8010 (e.g. "
    "PORT=8000 or --port 8000) — that's the only range the code-executor "
    "Service forwards; other ports are unreachable from browser_tool. Read "
    "<port> from the log tail below (or from background_process_status) if "
    "you did not pick it explicitly."
)


def _require_session() -> tuple[str | None, str | None]:
    """Return ``(session_name, error)``; error is set when no session is bound."""
    session_name = current_session_name()
    if session_name is None:
        return None, "Error: No session workspace is bound for this request."
    return session_name, None


def start_background_process(
    command: list[str],
    working_directory: str | None = None,
    name: str = _DEFAULT_NAME,
    env_vars: dict[str, str] | None = None,
) -> str:
    """Start a long-lived process (e.g. a dev server) in the code-executor container.

    Unlike ``run_command``, this returns immediately instead of waiting for the
    process to finish, so the caller can go on to use ``browser_tool`` against
    the port the process binds — at ``http://code-executor:<port>``, since
    ``browser_tool`` runs in a different pod/container (bind ``0.0.0.0``, not
    ``127.0.0.1``, and pick a port in 8000-8010, so it is reachable). Check on it with
    ``background_process_status`` and stop it with ``stop_background_process``
    (passing the same ``name``) when done — only a few processes may run per
    session at once.

    Args:
        command: Command and arguments as a list (no shell interpretation),
            e.g. ``["npm", "run", "dev"]``.
        working_directory: Optional directory to run the command in.
        name: Identifier for this process, reused to check status or stop it.
            Defaults to "dev-server".
        env_vars: Optional mapping of environment variable names to values
            injected into the process environment, merged on top of the
            container's own environment (PATH etc. stay intact). Variable
            names must be alphanumeric + underscores only, and names that
            look like secrets (e.g. ``*_TOKEN``, ``OPENAI_*``) are rejected —
            same rule as ``run_command``.

    Returns:
        A confirmation string with the pid, or an error string on failure.

    """
    if not isinstance(command, list) or not all(isinstance(c, str) for c in command):
        return "Error: 'command' must be a list of strings, e.g. ['npm', 'run', 'dev']."

    if working_directory and not validate_path(working_directory):
        return f"Error: Working directory '{working_directory}' is not allowed."

    if not is_command_safe(command, working_directory=working_directory):
        return "Error: Command is not allowed or failed security validation."

    if env_vars:
        for env_name in env_vars:
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", env_name):
                return (
                    f"Error: Invalid environment variable name '{env_name}'. "
                    "Only alphanumeric characters and underscores are allowed."
                )
            if _is_secret_env_var_name(env_name):
                return (
                    f"Error: Environment variable '{env_name}' looks like a "
                    "secret and cannot be passed to subprocesses."
                )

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
                tool_name=f"start_background_process({command[0]})",
                paths=paths or None,
            )
        except AgentAuthorizationError as exc:
            logger.warning("start_background_process_write_access_denied", error=exc)
            return f"Error: {exc}"

    session_name, error = _require_session()
    if error:
        return error

    executor_cwd = working_directory
    if working_directory:
        _, executor_cwd = resolve_executor_hosted_path(working_directory)
    executor_command = remap_command_paths_for_executor(command)

    logger.info(
        "starting_background_process",
        name=name,
        sanitized_command=sanitize_command_for_logging(executor_command),
    )
    result = call_executor_process_op(
        "start",
        {
            "session_name": session_name,
            "name": name,
            "command": executor_command,
            "working_directory": executor_cwd,
            "env_vars": env_vars or {},
        },
    )
    if result.get("error"):
        return f"Error: {result['error']}"
    return (
        f"Started background process '{name}' (pid {result['pid']}). "
        f"Logs: {result['log_path']}\n"
        f"{_BROWSER_URL_REMINDER}"
    )


def background_process_status(name: str = _DEFAULT_NAME) -> str:
    """Check whether a process started with ``start_background_process`` is still running.

    Args:
        name: The identifier passed to ``start_background_process``. Defaults
            to "dev-server".

    Returns:
        A status string including the recent log tail, or an error string.

    """
    session_name, error = _require_session()
    if error:
        return error

    result = call_executor_process_op(
        "status", {"session_name": session_name, "name": name}
    )
    if result.get("error"):
        return f"Error: {result['error']}"

    if result.get("pid") is None:
        return f"No process named '{name}' is tracked for this session."

    log_tail = result.get("log_tail") or "(no output captured yet)"
    if result.get("running"):
        return (
            f"Process '{name}' is running (pid {result['pid']}).\n"
            f"Recent output:\n{log_tail}\n"
            f"{_BROWSER_URL_REMINDER}"
        )
    return (
        f"Process '{name}' has exited (pid {result['pid']}, "
        f"exit code {result.get('exit_code')}).\nRecent output:\n{log_tail}"
    )


def stop_background_process(name: str = _DEFAULT_NAME) -> str:
    """Stop a process started with ``start_background_process``.

    Args:
        name: The identifier passed to ``start_background_process``. Defaults
            to "dev-server".

    Returns:
        A confirmation string including the final log tail, or an error string.

    """
    session_name, error = _require_session()
    if error:
        return error

    result = call_executor_process_op(
        "stop", {"session_name": session_name, "name": name}
    )
    if result.get("error"):
        return f"Error: {result['error']}"

    if not result.get("stopped"):
        return f"No process named '{name}' was running for this session."
    log_tail = result.get("log_tail") or "(no output captured)"
    return f"Stopped process '{name}'.\nFinal output:\n{log_tail}"
