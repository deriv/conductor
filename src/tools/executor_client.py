"""Shared HTTP client for the code-executor service.

Every tool that needs to run a shell command or touch a file must go through
the code-executor container rather than the conductor-server process's own
filesystem — this is what confines agent-driven execution to an isolated,
per-session workspace. This module centralizes the two request shapes
(`/execute` and `/files/*`) so the various `run_command` variants and
`github_review.py` don't each re-implement the HTTP call.

All helpers are synchronous (``httpx.Client``); ADK runs sync tools in
worker threads via ``src.tools.async_offload``, so parallel tool calls do
not block the server event loop.
"""

from __future__ import annotations

import asyncio
import contextvars
import inspect
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import httpx

from src.config.settings import settings

_HTTPX_LIMITS = httpx.Limits(max_connections=100, max_keepalive_connections=20)
# ponytail: one process-wide Client so keepalives are shared. Ceiling: httpx
# Client is not officially thread-safe; upgrade to AsyncClient if races appear.
_client_lock = threading.Lock()
_shared_client: httpx.Client | None = None

# Connect/write stay bounded so a down pod fails fast. Read is unbounded so a
# queued /execute is not aborted while waiting for a slot; the subprocess
# timeout still lives in the JSON body.
_HTTPX_TIMEOUT_BUFFER_SECONDS = 10.0
_EXECUTE_HTTP_TIMEOUT = httpx.Timeout(
    connect=_HTTPX_TIMEOUT_BUFFER_SECONDS, read=None, write=60.0, pool=10.0
)


class ExecutorNotConfiguredError(RuntimeError):
    """Raised when CODE_EXECUTOR_URL is not set."""


class ExecutorNoSessionError(RuntimeError):
    """Raised when no session workspace is bound for the current request."""


# Package managers whose "build" script/subcommand runs a production website
# build (Next.js/Vite/etc. static generation) — these can run well past the
# ordinary command timeout. Matches ``npm run build``, ``yarn build``,
# ``pnpm build``, ``npx next build``, ``next build``, ``build:<variant>`` script
# names, etc.
_BUILD_COMMAND_RUNNERS = frozenset({"npm", "yarn", "pnpm", "npx", "next"})


def _is_build_command(command: list[str]) -> bool:
    """Return True if *command* runs a website production build script."""
    if not command or os.path.basename(command[0]) not in _BUILD_COMMAND_RUNNERS:
        return False
    return any(arg == "build" or arg.startswith("build:") for arg in command[1:])


def resolve_executor_timeouts(command: list[str]) -> tuple[int, httpx.Timeout]:
    """Return ``(command_timeout_seconds, httpx_timeout)`` for *command*."""
    max_timeout = settings.CODE_EXECUTOR_MAX_COMMAND_TIMEOUT_SECONDS
    names = {os.path.basename(part) for part in command}
    if names & {"playwright-node-sdk", "hyperexecute"}:
        cmd_timeout = min(
            settings.CODE_EXECUTOR_TESTMU_COMMAND_TIMEOUT_SECONDS,
            max_timeout,
        )
    elif _is_build_command(command):
        cmd_timeout = min(
            settings.CODE_EXECUTOR_BUILD_COMMAND_TIMEOUT_SECONDS,
            max_timeout,
        )
    else:
        cmd_timeout = min(
            settings.CODE_EXECUTOR_DEFAULT_COMMAND_TIMEOUT_SECONDS,
            max_timeout,
        )
    return cmd_timeout, _EXECUTE_HTTP_TIMEOUT


# Playwright / npm often print the real failure on stdout while stderr is only
# "npm notice …". Cap so a huge report cannot blow the agent context.
_MAX_FAIL_OUTPUT_CHARS = 32_000


def format_failed_command_output(returncode: int, stdout: str, stderr: str) -> str:
    """Build the agent-facing failure string from both stdout and stderr."""

    def _clip(text: str) -> str:
        text = text or ""
        if len(text) <= _MAX_FAIL_OUTPUT_CHARS:
            return text
        return (
            text[:_MAX_FAIL_OUTPUT_CHARS] + f"\n… truncated ({len(text)} chars total)"
        )

    parts: list[str] = []
    out = _clip(stdout).rstrip()
    err = _clip(stderr).rstrip()
    if out:
        parts.append(out)
    if err:
        parts.append(err)
    body = "\n".join(parts) if parts else "(no stdout/stderr captured)"
    return f"Command failed with exit code {returncode}:\n{body}"


def _execute_request(
    *,
    session_name: str,
    command: list[str],
    working_directory: str | None,
    env_vars: dict[str, str] | None,
    input_text: str | None,
    timeout: float | httpx.Timeout | None,
    command_timeout: int | None,
) -> tuple[str, dict[str, Any], float | httpx.Timeout]:
    """Return ``(url, json_body, httpx_timeout)`` for ``/execute``."""
    if not settings.CODE_EXECUTOR_URL:
        raise ExecutorNotConfiguredError("CODE_EXECUTOR_URL is not configured.")

    if command_timeout is None or timeout is None:
        resolved_cmd, resolved_httpx = resolve_executor_timeouts(command)
        if command_timeout is None:
            command_timeout = resolved_cmd
        if timeout is None:
            timeout = resolved_httpx

    max_timeout = settings.CODE_EXECUTOR_MAX_COMMAND_TIMEOUT_SECONDS
    command_timeout = min(max(1, int(command_timeout)), max_timeout)
    return (
        f"{settings.CODE_EXECUTOR_URL}/execute",
        {
            "session_name": session_name,
            "command": command,
            "working_directory": working_directory,
            "env_vars": env_vars or {},
            "input_text": input_text,
            "timeout": command_timeout,
        },
        timeout,
    )


def _executor_headers() -> dict[str, str]:
    return {"x-executor-secret": settings.CODE_EXECUTOR_SECRET}


def run_sync(value: Any) -> Any:
    """Complete an awaitable from sync code; pass through sync mocks.

    Sync ADK tools run in worker threads (see ``async_offload``), so there is
    normally no running loop and ``asyncio.run`` works directly. When called
    on a thread that already runs a loop (e.g. ADK async APIs such as
    ``ToolContext.save_artifact`` bridged from a sync tool), ``asyncio.run``
    cannot nest, so hop to a worker and copy ContextVars (session workspace).
    """
    if not inspect.isawaitable(value):
        return value
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(value)
    ctx = contextvars.copy_context()
    with ThreadPoolExecutor(max_workers=1) as executor:
        return executor.submit(ctx.run, asyncio.run, value).result()


def _get_sync_client() -> httpx.Client:
    """Reuse one process-wide Client so keepalives are shared across tools."""
    global _shared_client
    client = _shared_client
    if client is None or client.is_closed:
        with _client_lock:
            if _shared_client is None or _shared_client.is_closed:
                _shared_client = httpx.Client(limits=_HTTPX_LIMITS)
            client = _shared_client
    return client


def run_executor_command(
    *,
    session_name: str,
    command: list[str],
    working_directory: str | None,
    env_vars: dict[str, str] | None,
    input_text: str | None,
    timeout: float | httpx.Timeout | None = None,
    command_timeout: int | None = None,
) -> tuple[str, str, int]:
    """POST a command to the code-executor's ``/execute`` endpoint.

    Returns ``(stdout, stderr, exit_code)``. Raises on transport/config errors
    so callers can distinguish those from a non-zero exit code.

    *command_timeout* is the executor subprocess limit (sent in the JSON body).
    *timeout* is the httpx client timeout. When omitted, connect is bounded
    and read waits for the FIFO queue plus the subprocess.
    """
    url, payload, http_timeout = _execute_request(
        session_name=session_name,
        command=command,
        working_directory=working_directory,
        env_vars=env_vars,
        input_text=input_text,
        timeout=timeout,
        command_timeout=command_timeout,
    )
    headers = _executor_headers()
    resp = _get_sync_client().post(
        url,
        json=payload,
        headers=headers,
        timeout=http_timeout,
    )
    resp.raise_for_status()
    data = resp.json()
    return data["stdout"], data["stderr"], data["exit_code"]


def _file_op_error(request_desc: str, exc: Exception) -> dict:
    if isinstance(exc, httpx.HTTPStatusError):
        hint = (
            " (this is almost always a CODE_EXECUTOR_SECRET mismatch between "
            "conductor-server and code-executor, not a bad path — check both "
            "services' env config)"
            if exc.response.status_code == 403  # noqa: PLR2004
            else ""
        )
        return {"error": f"Executor error on {request_desc}: {exc}{hint}"}
    return {"error": f"Executor error on {request_desc}: {exc}"}


def call_executor_file_op(endpoint: str, payload: dict) -> dict:
    """POST a file operation to the code-executor's `/files/<endpoint>`.

    Returns the JSON response dict. Network/HTTP errors are returned as
    ``{"error": "..."}`` so callers can handle them uniformly, matching the
    existing convention used by the file-system tool helpers. The error
    message always names the request (endpoint + path/session_name) since
    httpx's own exception text only contains the URL — without this, a
    caller-side log only ever shows "403 Forbidden for .../files/mkdir" with
    no way to tell which session/path triggered it.
    """
    path = payload.get("path") or payload.get("source") or payload.get("directory")
    request_desc = (
        f"files/{endpoint} session_name={payload.get('session_name')!r} path={path!r}"
    )
    try:
        resp = _get_sync_client().post(
            f"{settings.CODE_EXECUTOR_URL}/files/{endpoint}",
            json=payload,
            headers=_executor_headers(),
            timeout=30.0,
        )
        resp.raise_for_status()
        return resp.json()
    except Exception as exc:  # noqa: BLE001
        return _file_op_error(request_desc, exc)


def call_executor_process_op(endpoint: str, payload: dict) -> dict:
    """POST a background-process operation to `/process/<endpoint>`.

    Same error convention as :func:`call_executor_file_op`: transport/HTTP
    errors come back as ``{"error": "..."}`` so callers handle them uniformly.
    """
    request_desc = (
        f"process/{endpoint} session_name={payload.get('session_name')!r} "
        f"name={payload.get('name')!r}"
    )
    try:
        resp = _get_sync_client().post(
            f"{settings.CODE_EXECUTOR_URL}/process/{endpoint}",
            json=payload,
            headers=_executor_headers(),
            timeout=30.0,
        )
        resp.raise_for_status()
        return resp.json()
    except httpx.HTTPStatusError as exc:
        detail = ""
        try:
            body = exc.response.json()
        except ValueError:
            body = None
        if isinstance(body, dict):
            raw = body.get("detail", "")
            detail = raw if isinstance(raw, str) else str(raw)
        suffix = f": {detail}" if detail else ""
        return {"error": f"Executor error on {request_desc}: {exc}{suffix}"}
    except Exception as exc:  # noqa: BLE001
        return {"error": f"Executor error on {request_desc}: {exc}"}
