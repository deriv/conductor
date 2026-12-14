"""Standalone code-execution service.

Receives validated command and file-operation requests from conductor-server and
runs them inside this container's own filesystem.  All operations are confined
to the per-session workspace directory under
``CODE_EXECUTOR_WORKSPACE_PATH/exec/<session_name>``.

Auth: every request must carry the ``X-Executor-Secret`` header matching
``settings.CODE_EXECUTOR_SECRET``. Startup refuses an empty secret.
"""

import asyncio
import base64
import binascii
import hmac
import logging
import os
import re
import shutil
import signal
import subprocess  # nosec B404 — used only for pre-validated commands below
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Annotated

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.middleware.base import BaseHTTPMiddleware

from code_executor import github_app_auth, github_org
from code_executor.logging_setup import get_logger
from code_executor.settings import settings

logger = get_logger("code_executor")

# File ops must not share FastAPI's sync-threadpool with blocking ``/execute``.
# Dedicated pool so a long ``tree``/``search`` cannot starve ``/files/read``.
_FILE_IO = ThreadPoolExecutor(max_workers=32, thread_name_prefix="ce-files")

# Cap parallel ``/execute`` subprocesses so a Slack/cron burst cannot fork
# unbounded git/npm/playwright on this single replica. Extra callers FIFO-wait
# for a slot (no 429). File ops stay on ``_FILE_IO`` and are uncapped.
_MAX_CONCURRENT_EXECUTES = max(1, settings.CODE_EXECUTOR_MAX_CONCURRENT_EXECUTES)
_EXECUTE_SLOTS = asyncio.Semaphore(_MAX_CONCURRENT_EXECUTES)
_draining = False


async def _run_file_io[T](fn: Callable[[], T]) -> T:
    """Run local disk work off the asyncio loop."""
    return await asyncio.get_running_loop().run_in_executor(_FILE_IO, fn)


_WORKSPACE_PATH = settings.CODE_EXECUTOR_WORKSPACE_PATH
_SECRET = settings.CODE_EXECUTOR_SECRET
_TTL_MINUTES = settings.CODE_EXECUTOR_SESSION_TTL_MINUTES
_MAX_COMMAND_TIMEOUT_SECONDS = settings.CODE_EXECUTOR_MAX_COMMAND_TIMEOUT_SECONDS
_MAX_BINARY_FILE_BYTES = 25_000_000

# The container's own environment holds PATH, HOME, etc.  Per-request env_vars
# from the caller are merged on top.  Legacy GitHub credentials are always
# stripped for git/gh commands so execution cannot fall back to a static PAT.
_OWN_ENV: dict[str, str] = dict(os.environ)
_LEGACY_GITHUB_AUTH_ENV = {
    "GH_TOKEN",
    "GITHUB_TOKEN",
    "GIT_ASKPASS",
    "GIT_ASKPASS_TOKEN",
    "GIT_SSH_COMMAND",
    "SSH_AUTH_SOCK",
}
# Variables that redirect execution of an otherwise-allow-listed binary: the
# dynamic linker, interpreter start-up hooks, shell start-up files, and the git
# knobs that run a command (pager, editor, ssh, external diff, config injection).
_EXEC_HIJACK_ENV = {
    "BASH_ENV",
    "CDPATH",
    "ENV",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_DIR",
    "GIT_EDITOR",
    "GIT_EXEC_PATH",
    "GIT_EXTERNAL_DIFF",
    "GIT_INDEX_FILE",
    "GIT_PAGER",
    "GIT_PROXY_COMMAND",
    "GIT_SEQUENCE_EDITOR",
    "GIT_ASKPASS",
    "GIT_SSH",
    "GIT_SSH_COMMAND",
    "SSH_ASKPASS",
    "GIT_TEMPLATE_DIR",
    "GIT_WORK_TREE",
    "IFS",
    "NODE_OPTIONS",
    "NODE_REPL_EXTERNAL_MODULE",
    "PAGER",
    "PATH",
    "PERL5OPT",
    "PYTHONHOME",
    "PYTHONPATH",
    "PYTHONSTARTUP",
    "RUBYOPT",
    "SHELL",
    "VISUAL",
    "EDITOR",
    "ZDOTDIR",
}
_EXEC_HIJACK_ENV_PREFIXES = (
    "LD_",
    "DYLD_",
    "GIT_CONFIG",
    "NPM_CONFIG_",
    "NODE_OPTIONS",
    "BASH_FUNC_",
)

_TESTMU_SDK_ENV_ALIASES = {
    "LT_USERNAME": "TESTMU_USERNAME",
    "LT_ACCESS_KEY": "TESTMU_ACCESS_KEY",
    "LAMBDATEST_USERNAME": "TESTMU_USERNAME",
    "LAMBDATEST_ACCESS_KEY": "TESTMU_ACCESS_KEY",
}

# Written once at startup (see `_lifespan`); returns "x-access-token" for the
# username prompt and the token from GIT_ASKPASS_TOKEN for the password
# prompt, so a minted installation token authenticates `git` over HTTPS
# without ever appearing in argv or a remote URL.
_GIT_ASKPASS_PATH = os.path.join(_WORKSPACE_PATH, ".git-askpass.sh")
_GIT_ASKPASS_SCRIPT = (
    '#!/bin/sh\ncase "$1" in\n'
    '    Username*) echo "x-access-token" ;;\n'
    '    *) echo "$GIT_ASKPASS_TOKEN" ;;\n'
    "esac\n"
)


def _write_git_askpass_script() -> None:
    with open(_GIT_ASKPASS_PATH, "w", encoding="utf-8") as f:
        f.write(_GIT_ASKPASS_SCRIPT)
    os.chmod(_GIT_ASKPASS_PATH, 0o700)


def _is_github_command(command: list[str]) -> bool:
    return bool(command) and command[0] in ("git", "gh")


def _is_gh_project_command(command: list[str]) -> bool:
    return len(command) >= 2 and command[0] == "gh" and command[1] == "project"


def _sanitize_request_env(request_env: dict[str, str]) -> dict[str, str]:
    """Drop caller-supplied variables that would hijack execution.

    conductor-server already allow-lists these names
    (``src/utils/subprocess_env.py``), but the executor must not depend on its
    caller: anything holding ``CODE_EXECUTOR_SECRET`` can reach ``/execute``,
    and an allow-listed binary plus one of these variables is arbitrary code
    execution in a container that mints GitHub App installation tokens.

    Deliberately a deny-list, so a gap here is unlikely to line up with a gap in
    the server-side allow-list.
    """
    clean: dict[str, str] = {}
    for name, value in request_env.items():
        upper = name.upper()
        if upper in _EXEC_HIJACK_ENV or upper.startswith(_EXEC_HIJACK_ENV_PREFIXES):
            logger.warning("execute_env_var_stripped", extra={"env_var": name})
            continue
        clean[name] = value
    return clean


def _executor_env(command: list[str], request_env: dict[str, str]) -> dict[str, str]:
    """Return the subprocess environment for a validated command."""
    env = dict(_OWN_ENV)
    incoming = _sanitize_request_env(request_env)
    if _is_github_command(command):
        for name in _LEGACY_GITHUB_AUTH_ENV:
            env.pop(name, None)
            incoming.pop(name, None)
    merged = {**env, **incoming}
    for alias, source in _TESTMU_SDK_ENV_ALIASES.items():
        value = _OWN_ENV.get(source, "").strip()
        if value:
            merged[alias] = value
    return merged


def _github_auth_env(
    command: list[str],
    cwd: str,
    request_env: dict[str, str] | None = None,
) -> dict[str, str]:
    """Mint a fresh per-org installation token and return env vars to inject.

    Returns ``{}`` when the command isn't ``git``/``gh`` or the target org can't
    be resolved (e.g. local ``git commit``).  Once the target org is known, the
    GitHub App must be configured and mint failures are raised — there is no
    static ``GH_TOKEN`` fallback.

    Concurrent multi-user traffic shares one cached installation token per org
    (see ``github_app_auth.mint_installation_token``). Do not use a shared PAT
    for production ``gh project`` — grant the App Organization → Projects instead.
    """
    if not _is_github_command(command):
        return {}

    org = github_org.resolve_org(command, cwd, env_hint=request_env)
    if not org:
        return {}

    if not github_app_auth.is_configured():
        # Local/dev only: optional PAT for gh project when the App is absent.
        if _is_gh_project_command(command):
            project_token = _OWN_ENV.get("GITHUB_PROJECT_ACCESS_TOKEN", "").strip()
            if project_token:
                return {"GH_TOKEN": project_token, "GITHUB_TOKEN": project_token}
        raise github_app_auth.GitHubAppAuthError(
            "GitHub App is required for git/gh commands targeting a GitHub org; "
            "set GITHUB_APP_ID and GITHUB_APP_PRIVATE_KEY."
        )

    try:
        token = github_app_auth.mint_installation_token(org)
    except Exception as exc:
        logger.warning("github_app_token_mint_failed org=%s", org, exc_info=True)
        raise github_app_auth.GitHubAppAuthError(
            f"Failed to mint GitHub App installation token for org '{org}': {exc}"
        ) from exc

    env = {"GH_TOKEN": token, "GITHUB_TOKEN": token}
    if command[0] == "git":
        env.update(
            {
                "GIT_ASKPASS": _GIT_ASKPASS_PATH,
                "GIT_ASKPASS_TOKEN": token,
                "GIT_TERMINAL_PROMPT": "0",
            }
        )
    return env


# ── Startup ───────────────────────────────────────────────────────────────────


def _ensure_git_home() -> None:
    """Point HOME at a writable dir under the workspace for ~/.gitconfig."""
    git_home = os.path.join(_WORKSPACE_PATH, ".git-home")
    os.makedirs(git_home, exist_ok=True)
    _OWN_ENV["HOME"] = git_home


def _configure_git_user() -> None:
    """Set global git identity from settings.GITHUB_USERNAME / GIT_USER_EMAIL."""
    username = settings.GITHUB_USERNAME.strip()
    email = settings.GIT_USER_EMAIL.strip()
    if not username or not email:
        logger.warning(
            "git_user_not_configured: set GITHUB_USERNAME and GIT_USER_EMAIL"
        )
        return
    for key, value in (("user.name", username), ("user.email", email)):
        result = subprocess.run(  # nosec
            ["git", "config", "--global", key, value],
            check=False,
            capture_output=True,
            text=True,
            env=_OWN_ENV,
        )
        if result.returncode != 0:
            logger.warning(
                "git_config_global_failed key=%s stderr=%s",
                key,
                result.stderr.strip(),
            )


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    if not _SECRET.strip() or _SECRET == "replace-with-strong-random-token":  # nosec B105: placeholder rejection
        raise ValueError(
            "Set CODE_EXECUTOR_SECRET to a generated secret before starting the executor."
        )
    logger.info(
        "code_executor_starting",
        extra={
            "workspace_path": _WORKSPACE_PATH,
            "session_ttl_minutes": _TTL_MINUTES,
            "github_app_configured": github_app_auth.is_configured(),
        },
    )
    os.makedirs(os.path.join(_WORKSPACE_PATH, "exec"), exist_ok=True)
    _ensure_git_home()
    _configure_git_user()
    if github_app_auth.is_configured():
        _write_git_askpass_script()
    asyncio.create_task(_reaper_loop(), name="workspace-reaper")
    yield
    logger.info("code_executor_stopping")


app = FastAPI(lifespan=_lifespan)


class _AccessLogMiddleware(BaseHTTPMiddleware):
    """Log method/path/status/duration for non-health requests."""

    async def dispatch(self, request: Request, call_next):
        if request.url.path == "/health":
            return await call_next(request)
        started = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:
            duration_ms = round((time.perf_counter() - started) * 1000)
            logger.exception(
                "http_request_failed",
                extra={
                    "method": request.method,
                    "path": request.url.path,
                    "duration_ms": duration_ms,
                },
            )
            raise
        duration_ms = round((time.perf_counter() - started) * 1000)
        level = logging.WARNING if response.status_code >= 400 else logging.INFO
        logger.log(
            level,
            "http_request",
            extra={
                "method": request.method,
                "path": request.url.path,
                "status_code": response.status_code,
                "duration_ms": duration_ms,
            },
        )
        return response


app.add_middleware(_AccessLogMiddleware)


@app.exception_handler(Exception)
async def _unhandled_exception_handler(request: Request, exc: Exception):
    """Catch unexpected errors so Datadog sees a structured error event."""
    logger.exception(
        "unhandled_exception",
        extra={"method": request.method, "path": request.url.path},
    )
    return JSONResponse(status_code=500, content={"detail": "Internal server error"})


# ── Auth + path helpers ───────────────────────────────────────────────────────


def _check_auth(secret: str) -> None:
    """Reject a request whose ``X-Executor-Secret`` does not match.

    Fails closed when the secret is unset — ``_lifespan`` refuses to start
    without one, but an import path that skips lifespan must not authenticate
    nothing. Constant-time compare so the secret cannot be recovered byte by
    byte from response timing.
    """
    if not _SECRET or not hmac.compare_digest(secret, _SECRET):
        logger.warning("auth_rejected")
        raise HTTPException(status_code=403, detail="Forbidden")


def _command_bin(command: list[str]) -> str:
    """Return argv[0] only — never log full argv (may contain secrets)."""
    return command[0] if command else "(empty)"


def _workspace_root(session_name: str) -> str:
    """Return the session workspace root, rejecting traversal attempts."""
    safe = os.path.basename(session_name)
    if not safe or safe in {".", ".."}:
        raise HTTPException(status_code=400, detail="Invalid session_name")
    return os.path.join(_WORKSPACE_PATH, "exec", safe)


def _validate_path(path: str, ws_root: str) -> str:
    """Raise 400 if *path* escapes *ws_root*."""
    real_path = os.path.realpath(path)
    real_ws = os.path.realpath(ws_root)
    if real_path != real_ws and not real_path.startswith(real_ws + os.sep):
        raise HTTPException(
            status_code=400, detail="path is outside the session workspace"
        )
    return path


def _touch_workspace(ws_root: str) -> None:
    """Update the workspace mtime so the reaper restarts its idle countdown."""
    try:
        now = time.time()
        os.utime(ws_root, (now, now))
    except OSError:
        pass


def _ensure_directory(path: str) -> str | None:
    """Create *path* (with parents) if missing; return an error message on failure.

    ``os.makedirs(..., exist_ok=True)`` only tolerates an existing *directory* —
    if *path* (or one of its components) already exists as a regular file, it
    still raises ``FileExistsError``/``NotADirectoryError``. Callers sometimes
    pass a file path as ``working_directory``; that must surface as a clean
    error response, not an unhandled 500.
    """
    if os.path.isdir(path):
        return None
    if os.path.lexists(path):
        return f"Path exists and is not a directory: {path}"
    try:
        os.makedirs(path, exist_ok=True)
    except OSError as exc:
        # FileExistsError/NotADirectoryError: lost a race with a concurrent
        # file creation, or an intermediate path component is a regular file.
        return f"Cannot create directory {path}: {exc}"
    return None


# ── Workspace reaper ──────────────────────────────────────────────────────────


async def _reaper_loop() -> None:
    ttl = max(60, _TTL_MINUTES * 60)
    interval = min(300, max(60, ttl // 10))
    while True:
        await asyncio.sleep(interval)
        try:
            _reap_idle_workspaces(ttl)
        except Exception:
            logger.exception("workspace reaper pass failed")


def _reap_idle_workspaces(ttl_seconds: int) -> None:
    base = os.path.join(_WORKSPACE_PATH, "exec")
    try:
        entries = list(os.scandir(base))
    except FileNotFoundError:
        return
    cutoff = time.time() - ttl_seconds
    for entry in entries:
        if entry.is_dir():
            try:
                if entry.stat().st_mtime < cutoff:
                    logger.info(
                        "workspace_reaped",
                        extra={"session_name": entry.name, "ttl_seconds": ttl_seconds},
                    )
                    _kill_processes_for_session(entry.name)
                    shutil.rmtree(entry.path, ignore_errors=True)
            except OSError:
                pass


# ── Health ────────────────────────────────────────────────────────────────────


@app.get("/health")
async def health() -> dict:
    if _draining:
        return {"status": "draining"}
    return {"status": "ok"}


@app.post("/drain")
async def drain(  # nosec B107 — auth header, not a hardcoded password
    x_executor_secret: Annotated[str, Header()] = "",
) -> dict:
    """Reject new /execute and wait for in-flight slots (preStop hook).

    Authenticated like every other endpoint: draining is irreversible for the
    life of the process, so an unauthenticated caller could otherwise disable
    the executor permanently with one request. The Kubernetes preStop hook
    passes the same ``CODE_EXECUTOR_SECRET``.
    """
    _check_auth(x_executor_secret)
    global _draining
    _draining = True
    held = 0
    try:
        for _ in range(_MAX_CONCURRENT_EXECUTES):
            await asyncio.wait_for(_EXECUTE_SLOTS.acquire(), timeout=120)
            held += 1
    except TimeoutError:
        logger.warning("code_executor_drain_timeout", slots_held=held)
    return {"status": "draining", "slots_held": held}


# ── Command execution ─────────────────────────────────────────────────────────


class ExecuteRequest(BaseModel):
    session_name: str
    command: list[str]
    working_directory: str | None = None
    input_text: str | None = None
    env_vars: dict[str, str] = {}
    timeout: int = settings.CODE_EXECUTOR_DEFAULT_COMMAND_TIMEOUT_SECONDS


class ExecuteResponse(BaseModel):
    stdout: str
    stderr: str
    exit_code: int


@app.post("/execute")
async def execute(  # nosec B107 — auth header, not a hardcoded password
    req: ExecuteRequest,
    x_executor_secret: Annotated[str, Header()] = "",
) -> ExecuteResponse:
    _check_auth(x_executor_secret)
    if _draining:
        raise HTTPException(status_code=503, detail="code-executor is draining")
    started = time.perf_counter()
    cmd_bin = _command_bin(req.command)
    ws_root = _workspace_root(req.session_name)
    await _EXECUTE_SLOTS.acquire()
    try:
        return await _run_execute(req, ws_root, cmd_bin, started)
    finally:
        _EXECUTE_SLOTS.release()


async def _run_execute(
    req: ExecuteRequest,
    ws_root: str,
    cmd_bin: str,
    started: float,
) -> ExecuteResponse:
    ws_error = _ensure_directory(ws_root)
    if ws_error is not None:
        logger.warning(
            "execute_workspace_not_a_directory",
            extra={"session_name": req.session_name, "error": ws_error},
        )
        return ExecuteResponse(stdout="", stderr=ws_error, exit_code=126)
    _touch_workspace(ws_root)

    cwd = (
        _validate_path(req.working_directory, ws_root)
        if req.working_directory
        else ws_root
    )
    # Callers (e.g. clone_repository) may pass a working_directory that hasn't
    # been created yet — ensure it exists so subprocess.run doesn't raise
    # FileNotFoundError for a missing cwd (which would be misreported below as
    # a missing executable). If the path already exists as a *file* (the agent
    # passed a file path as working_directory), fail cleanly instead of letting
    # os.makedirs raise FileExistsError out of the endpoint.
    dir_error = _ensure_directory(cwd)
    if dir_error is not None:
        logger.warning(
            "execute_working_directory_not_a_directory",
            extra={
                "session_name": req.session_name,
                "command": cmd_bin,
                "error": dir_error,
            },
        )
        return ExecuteResponse(stdout="", stderr=dir_error, exit_code=126)

    try:
        github_env = await asyncio.to_thread(
            _github_auth_env, req.command, cwd, req.env_vars
        )
    except github_app_auth.GitHubAppAuthError as exc:
        logger.warning(
            "execute_github_auth_failed",
            extra={
                "session_name": req.session_name,
                "command": cmd_bin,
                "error": str(exc),
            },
        )
        return ExecuteResponse(stdout="", stderr=str(exc), exit_code=128)
    env = {**_executor_env(req.command, req.env_vars), **github_env}

    # Clamp so clients cannot request unbounded subprocess runs.
    command_timeout = min(max(1, int(req.timeout)), _MAX_COMMAND_TIMEOUT_SECONDS)

    try:
        proc = await asyncio.create_subprocess_exec(
            *req.command,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            stdin=(
                asyncio.subprocess.PIPE
                if req.input_text is not None
                else asyncio.subprocess.DEVNULL
            ),
            cwd=cwd,
            env=env,
            start_new_session=True,
        )
    except FileNotFoundError:
        logger.warning(
            "execute_command_not_found",
            extra={"session_name": req.session_name, "command": cmd_bin},
        )
        return ExecuteResponse(
            stdout="",
            stderr=f"Command not found: {req.command[0] if req.command else '(empty)'}",
            exit_code=127,
        )

    stdin_bytes = req.input_text.encode("utf-8") if req.input_text is not None else None
    try:
        stdout_b, stderr_b = await asyncio.wait_for(
            proc.communicate(input=stdin_bytes),
            timeout=command_timeout,
        )
        exit_code = proc.returncode if proc.returncode is not None else 0
        duration_ms = round((time.perf_counter() - started) * 1000)
        log_extra = {
            "session_name": req.session_name,
            "command": cmd_bin,
            "exit_code": exit_code,
            "duration_ms": duration_ms,
            "timeout_s": command_timeout,
        }
        if exit_code != 0:
            logger.warning("execute_finished", extra=log_extra)
        else:
            logger.info("execute_finished", extra=log_extra)
        return ExecuteResponse(
            stdout=(stdout_b or b"").decode("utf-8", errors="replace"),
            stderr=(stderr_b or b"").decode("utf-8", errors="replace"),
            exit_code=exit_code,
        )
    except TimeoutError:
        # A shell-wrapped command (e.g. `npm run dev`) forks its real server
        # into the same process group as this subprocess. Kill the whole group
        # so the child cannot keep the port (see stop_background_process).
        await _kill_asyncio_subprocess(proc)
        stdout_b, stderr_b = b"", b""
        try:
            leftover_out, leftover_err = await asyncio.wait_for(
                proc.communicate(), timeout=2
            )
            stdout_b, stderr_b = leftover_out or b"", leftover_err or b""
        except (TimeoutError, ProcessLookupError):
            pass
        timeout_msg = f"Command timed out after {command_timeout}s"
        partial_err = stderr_b.decode("utf-8", errors="replace").rstrip()
        stderr_msg = "\n".join(p for p in (partial_err, timeout_msg) if p)
        logger.warning(
            "execute_timed_out",
            extra={
                "session_name": req.session_name,
                "command": cmd_bin,
                "duration_ms": round((time.perf_counter() - started) * 1000),
                "timeout_s": command_timeout,
            },
        )
        return ExecuteResponse(
            stdout=stdout_b.decode("utf-8", errors="replace"),
            stderr=stderr_msg,
            exit_code=124,
        )


# ── Background processes ──────────────────────────────────────────────────────
#
# `/execute` awaits the subprocess on the event loop so `/files/*` stay
# responsive. These endpoints track detached processes (e.g. a dev server the
# Spec-based Coder agent starts so its browser tool has something to look at)
# per (session_name, name), keyed in-memory since this service has a single
# replica per the code-executor Deployment.

_MAX_PROCESSES_PER_SESSION = 3
_PROCESS_STOP_GRACE_SECONDS = 5
_PROCESS_LOG_TAIL_CHARS = 8000
_PROCESS_NAME_RE = re.compile(r"[^A-Za-z0-9_.-]")


@dataclass
class _TrackedProcess:
    popen: subprocess.Popen
    log_path: str
    started_at: float


_PROCESSES: dict[tuple[str, str], _TrackedProcess] = {}
_PROCESSES_LOCK = threading.Lock()


def _session_process_count(session_name: str) -> int:
    """Count tracked processes for *session_name*. Caller must hold the lock."""
    return sum(1 for key in _PROCESSES if key[0] == session_name)


def _tail_log(log_path: str, max_chars: int = _PROCESS_LOG_TAIL_CHARS) -> str:
    try:
        with open(log_path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - max_chars * 4))
            data = f.read()
    except OSError:
        return ""
    return data.decode("utf-8", errors="replace")[-max_chars:]


async def _kill_asyncio_subprocess(proc: asyncio.subprocess.Process) -> None:
    """SIGTERM the process group, then SIGKILL if it ignores the grace period."""
    if proc.pid is None:
        return
    try:
        pgid = os.getpgid(proc.pid)
    except ProcessLookupError:
        return
    try:
        os.killpg(pgid, signal.SIGTERM)
        await asyncio.wait_for(proc.wait(), timeout=_PROCESS_STOP_GRACE_SECONDS)
        return
    except (TimeoutError, ProcessLookupError):
        pass
    try:
        os.killpg(pgid, signal.SIGKILL)
        await asyncio.wait_for(proc.wait(), timeout=2)
    except (TimeoutError, ProcessLookupError):
        return


def _terminate_process(popen: subprocess.Popen) -> None:
    """SIGTERM the process group, escalating to SIGKILL after a grace period."""
    if popen.poll() is not None:
        return
    try:
        pgid = os.getpgid(popen.pid)
    except ProcessLookupError:
        return
    try:
        os.killpg(pgid, signal.SIGTERM)
        popen.wait(timeout=_PROCESS_STOP_GRACE_SECONDS)
        return
    except subprocess.TimeoutExpired:
        pass
    except ProcessLookupError:
        return
    try:
        os.killpg(pgid, signal.SIGKILL)
        popen.wait(timeout=2)
    except (ProcessLookupError, subprocess.TimeoutExpired):
        pass


def _kill_processes_for_session(session_name: str) -> None:
    """Stop and untrack every process registered under *session_name*."""
    with _PROCESSES_LOCK:
        keys = [key for key in _PROCESSES if key[0] == session_name]
        tracked_list = [_PROCESSES.pop(key) for key in keys]
    for tracked in tracked_list:
        _terminate_process(tracked.popen)


class ProcessStartRequest(BaseModel):
    session_name: str
    name: str
    command: list[str]
    working_directory: str | None = None
    env_vars: dict[str, str] = {}


class ProcessStartResponse(BaseModel):
    pid: int
    log_path: str


class ProcessRequest(BaseModel):
    session_name: str
    name: str


class ProcessStatusResponse(BaseModel):
    running: bool
    pid: int | None = None
    exit_code: int | None = None
    log_tail: str = ""


class ProcessStopResponse(BaseModel):
    stopped: bool
    log_tail: str = ""


@app.post("/process/start")
def process_start(  # nosec B107 — auth header, not a hardcoded password
    req: ProcessStartRequest,
    x_executor_secret: Annotated[str, Header()] = "",
) -> ProcessStartResponse:
    _check_auth(x_executor_secret)

    ws_root = _workspace_root(req.session_name)
    ws_error = _ensure_directory(ws_root)
    if ws_error is not None:
        raise HTTPException(status_code=400, detail=ws_error)
    _touch_workspace(ws_root)

    cwd = (
        _validate_path(req.working_directory, ws_root)
        if req.working_directory
        else ws_root
    )
    # Same guard as /execute: a file path passed as working_directory must be a
    # clean 400, not a FileExistsError out of os.makedirs.
    dir_error = _ensure_directory(cwd)
    if dir_error is not None:
        raise HTTPException(status_code=400, detail=dir_error)

    key = (req.session_name, req.name)
    with _PROCESSES_LOCK:
        existing = _PROCESSES.get(key)
        if existing is not None:
            if existing.popen.poll() is None:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"Process '{req.name}' is already running "
                        f"(pid {existing.popen.pid}). Stop it first."
                    ),
                )
            del _PROCESSES[key]  # already exited — drop the stale entry

        if _session_process_count(req.session_name) >= _MAX_PROCESSES_PER_SESSION:
            raise HTTPException(
                status_code=429,
                detail=(
                    f"Session already has {_MAX_PROCESSES_PER_SESSION} tracked "
                    "background processes. Stop one before starting another."
                ),
            )

    # Popen + log-file setup are slow (fork/exec, disk I/O) and don't touch
    # _PROCESSES, so they run outside the lock to avoid blocking status/stop
    # calls for unrelated sessions.
    # ponytail: brief unlocked window between the checks above and the insert
    # below means a concurrent duplicate-name start could race past the
    # 409/429 checks; accepted here (rare, same-session double-call) rather
    # than adding a reservation placeholder — revisit if double-starts happen.
    log_dir = os.path.join(ws_root, ".process-logs")
    os.makedirs(log_dir, exist_ok=True)
    safe_name = _PROCESS_NAME_RE.sub("_", req.name) or "process"
    log_path = os.path.join(log_dir, f"{safe_name}.log")

    env = _executor_env(req.command, req.env_vars)
    log_file = open(log_path, "w", encoding="utf-8")
    try:
        popen = subprocess.Popen(  # nosec — caller has pre-validated command safety
            req.command,
            cwd=cwd,
            env=env,
            stdout=log_file,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=400,
            detail=f"Command not found: {req.command[0] if req.command else '(empty)'}",
        ) from exc
    finally:
        log_file.close()

    with _PROCESSES_LOCK:
        _PROCESSES[key] = _TrackedProcess(
            popen=popen, log_path=log_path, started_at=time.time()
        )
    logger.info(
        "process_started",
        extra={
            "session_name": req.session_name,
            "process_name": req.name,
            "pid": popen.pid,
            "command": _command_bin(req.command),
        },
    )
    return ProcessStartResponse(pid=popen.pid, log_path=log_path)


@app.post("/process/status")
def process_status(  # nosec B107 — auth header, not a hardcoded password
    req: ProcessRequest,
    x_executor_secret: Annotated[str, Header()] = "",
) -> ProcessStatusResponse:
    _check_auth(x_executor_secret)
    ws_root = _workspace_root(req.session_name)
    _touch_workspace(ws_root)

    key = (req.session_name, req.name)
    with _PROCESSES_LOCK:
        tracked = _PROCESSES.get(key)
        if tracked is None:
            return ProcessStatusResponse(running=False)
        exit_code = tracked.popen.poll()
        log_tail = _tail_log(tracked.log_path)
        if exit_code is None:
            return ProcessStatusResponse(
                running=True, pid=tracked.popen.pid, log_tail=log_tail
            )
        del _PROCESSES[key]
        return ProcessStatusResponse(
            running=False,
            pid=tracked.popen.pid,
            exit_code=exit_code,
            log_tail=log_tail,
        )


@app.post("/process/stop")
def process_stop(  # nosec B107 — auth header, not a hardcoded password
    req: ProcessRequest,
    x_executor_secret: Annotated[str, Header()] = "",
) -> ProcessStopResponse:
    _check_auth(x_executor_secret)
    ws_root = _workspace_root(req.session_name)
    _touch_workspace(ws_root)

    key = (req.session_name, req.name)
    with _PROCESSES_LOCK:
        tracked = _PROCESSES.pop(key, None)
    if tracked is None:
        return ProcessStopResponse(stopped=False)
    pid = tracked.popen.pid
    _terminate_process(tracked.popen)
    logger.info(
        "process_stopped",
        extra={
            "session_name": req.session_name,
            "process_name": req.name,
            "pid": pid,
        },
    )
    return ProcessStopResponse(stopped=True, log_tail=_tail_log(tracked.log_path))


# ── File operation models ─────────────────────────────────────────────────────


class FilePathRequest(BaseModel):
    session_name: str
    path: str


class FileWriteRequest(BaseModel):
    session_name: str
    path: str
    content: str


class FileBinaryWriteRequest(BaseModel):
    session_name: str
    path: str
    content_base64: str


class FileEditRequest(BaseModel):
    session_name: str
    path: str
    search_pattern: str
    replace_with: str


class FileMoveRequest(BaseModel):
    session_name: str
    source: str
    destination: str


class FileTreeRequest(BaseModel):
    session_name: str
    path: str
    max_depth: int | None = None
    show_hidden: bool = False


class FileSearchRequest(BaseModel):
    session_name: str
    directory: str
    regex_pattern: str


# ── File endpoints ────────────────────────────────────────────────────────────


@app.post("/files/read")
async def files_read(  # nosec B107 — auth header, not a hardcoded password
    req: FilePathRequest,
    x_executor_secret: Annotated[str, Header()] = "",
) -> dict:
    _check_auth(x_executor_secret)
    ws_root = _workspace_root(req.session_name)
    _validate_path(req.path, ws_root)
    _touch_workspace(ws_root)

    def _body() -> dict:
        try:
            with open(req.path, encoding="utf-8") as f:
                return {"content": f.read()}
        except FileNotFoundError:
            return {"error": f"File not found: {req.path}"}
        except UnicodeDecodeError:
            return {
                "error": (
                    f"File is not valid UTF-8 text (likely binary): {req.path}. "
                    "Use the binary/media file read tool instead of read_text_file."
                )
            }
        except IsADirectoryError:
            return {"error": f"Path is a directory, not a file: {req.path}"}
        except Exception as exc:
            return {"error": str(exc)}

    return await _run_file_io(_body)


@app.post("/files/read_binary")
async def files_read_binary(  # nosec B107 — auth header, not a hardcoded password
    req: FilePathRequest,
    x_executor_secret: Annotated[str, Header()] = "",
) -> dict:
    """Read a bounded binary file from the caller's session workspace."""
    _check_auth(x_executor_secret)
    ws_root = _workspace_root(req.session_name)
    _validate_path(req.path, ws_root)
    _touch_workspace(ws_root)

    def _body() -> dict:
        try:
            size = os.path.getsize(req.path)
            if size > _MAX_BINARY_FILE_BYTES:
                return {
                    "error": (
                        f"Binary file is {size} bytes; maximum is "
                        f"{_MAX_BINARY_FILE_BYTES} bytes."
                    )
                }
            with open(req.path, "rb") as f:
                content = f.read()
            return {
                "content_base64": base64.b64encode(content).decode("ascii"),
                "size": len(content),
            }
        except FileNotFoundError:
            return {"error": f"File not found: {req.path}"}
        except Exception as exc:
            return {"error": str(exc)}

    return await _run_file_io(_body)


@app.post("/files/write")
async def files_write(  # nosec B107 — auth header, not a hardcoded password
    req: FileWriteRequest,
    x_executor_secret: Annotated[str, Header()] = "",
) -> dict:
    _check_auth(x_executor_secret)
    ws_root = _workspace_root(req.session_name)
    _validate_path(req.path, ws_root)
    _touch_workspace(ws_root)

    def _body() -> dict:
        try:
            os.makedirs(os.path.dirname(req.path) or ".", exist_ok=True)
            with open(req.path, "w", encoding="utf-8") as f:
                f.write(req.content)
            return {"success": True, "path": req.path}
        except Exception as exc:
            return {"error": str(exc)}

    return await _run_file_io(_body)


@app.post("/files/write_binary")
async def files_write_binary(  # nosec B107 — auth header, not a hardcoded password
    req: FileBinaryWriteRequest,
    x_executor_secret: Annotated[str, Header()] = "",
) -> dict:
    """Write base64-encoded bytes into the caller's session workspace."""
    _check_auth(x_executor_secret)
    ws_root = _workspace_root(req.session_name)
    _validate_path(req.path, ws_root)
    _touch_workspace(ws_root)

    def _body() -> dict:
        try:
            content = base64.b64decode(req.content_base64, validate=True)
            if len(content) > _MAX_BINARY_FILE_BYTES:
                return {
                    "error": (
                        f"Binary content is {len(content)} bytes; maximum is "
                        f"{_MAX_BINARY_FILE_BYTES} bytes."
                    )
                }
            os.makedirs(os.path.dirname(req.path) or ".", exist_ok=True)
            with open(req.path, "wb") as f:
                f.write(content)
            return {"success": True, "path": req.path, "size": len(content)}
        except (binascii.Error, ValueError):
            return {"error": "content_base64 must be valid base64 data."}
        except Exception as exc:
            return {"error": str(exc)}

    return await _run_file_io(_body)


@app.post("/files/stat")
async def files_stat(  # nosec B107 — auth header, not a hardcoded password
    req: FilePathRequest,
    x_executor_secret: Annotated[str, Header()] = "",
) -> dict:
    """Return metadata without requiring the API server to mount the workspace."""
    _check_auth(x_executor_secret)
    ws_root = _workspace_root(req.session_name)
    _validate_path(req.path, ws_root)
    _touch_workspace(ws_root)

    def _body() -> dict:
        try:
            stat_result = os.stat(req.path)
            return {
                "exists": True,
                "is_file": os.path.isfile(req.path),
                "is_dir": os.path.isdir(req.path),
                "size": stat_result.st_size,
            }
        except FileNotFoundError:
            return {"exists": False, "is_file": False, "is_dir": False, "size": 0}
        except Exception as exc:
            return {"error": str(exc)}

    return await _run_file_io(_body)


@app.post("/files/append")
async def files_append(  # nosec B107 — auth header, not a hardcoded password
    req: FileWriteRequest,
    x_executor_secret: Annotated[str, Header()] = "",
) -> dict:
    """Append content to an existing file (same contract as write, mode ``a``)."""
    _check_auth(x_executor_secret)
    ws_root = _workspace_root(req.session_name)
    _validate_path(req.path, ws_root)
    _touch_workspace(ws_root)

    def _body() -> dict:
        try:
            os.makedirs(os.path.dirname(req.path) or ".", exist_ok=True)
            with open(req.path, "a", encoding="utf-8") as f:
                f.write(req.content)
            return {"success": True, "path": req.path}
        except Exception as exc:
            return {"error": str(exc)}

    return await _run_file_io(_body)


@app.post("/files/edit")
async def files_edit(  # nosec B107 — auth header, not a hardcoded password
    req: FileEditRequest,
    x_executor_secret: Annotated[str, Header()] = "",
) -> dict:
    _check_auth(x_executor_secret)
    ws_root = _workspace_root(req.session_name)
    _validate_path(req.path, ws_root)
    _touch_workspace(ws_root)

    def _body() -> dict:
        try:
            with open(req.path, encoding="utf-8") as f:
                content = f.read()
            with open(req.path, "w", encoding="utf-8") as f:
                f.write(content.replace(req.search_pattern, req.replace_with))
            return {"success": True, "path": req.path}
        except FileNotFoundError:
            return {"error": f"File not found: {req.path}"}
        except Exception as exc:
            return {"error": str(exc)}

    return await _run_file_io(_body)


@app.post("/files/delete")
async def files_delete(  # nosec B107 — auth header, not a hardcoded password
    req: FilePathRequest,
    x_executor_secret: Annotated[str, Header()] = "",
) -> dict:
    _check_auth(x_executor_secret)
    ws_root = _workspace_root(req.session_name)
    _validate_path(req.path, ws_root)
    _touch_workspace(ws_root)

    def _body() -> dict:
        try:
            os.remove(req.path)
            return {"success": True, "path": req.path}
        except FileNotFoundError:
            return {"error": f"File not found: {req.path}"}
        except IsADirectoryError:
            return {"error": f"Path is a directory: {req.path}"}
        except Exception as exc:
            return {"error": str(exc)}

    return await _run_file_io(_body)


@app.post("/files/rmtree")
async def files_rmtree(  # nosec B107 — auth header, not a hardcoded password
    req: FilePathRequest,
    x_executor_secret: Annotated[str, Header()] = "",
) -> dict:
    """Recursively delete a directory (e.g. a cloned repo checkout)."""
    _check_auth(x_executor_secret)
    ws_root = _workspace_root(req.session_name)
    _validate_path(req.path, ws_root)
    _touch_workspace(ws_root)

    def _body() -> dict:
        try:
            if not os.path.isdir(req.path):
                return {"error": f"Not a directory: {req.path}"}
            shutil.rmtree(req.path)
            return {"success": True, "path": req.path}
        except FileNotFoundError:
            return {"error": f"Directory not found: {req.path}"}
        except Exception as exc:
            return {"error": str(exc)}

    return await _run_file_io(_body)


@app.post("/files/move")
async def files_move(  # nosec B107 — auth header, not a hardcoded password
    req: FileMoveRequest,
    x_executor_secret: Annotated[str, Header()] = "",
) -> dict:
    _check_auth(x_executor_secret)
    ws_root = _workspace_root(req.session_name)
    _validate_path(req.source, ws_root)
    _validate_path(req.destination, ws_root)
    _touch_workspace(ws_root)

    def _body() -> dict:
        try:
            shutil.move(req.source, req.destination)
            return {
                "success": True,
                "source": req.source,
                "destination": req.destination,
            }
        except Exception as exc:
            return {"error": str(exc)}

    return await _run_file_io(_body)


@app.post("/files/mkdir")
async def files_mkdir(  # nosec B107 — auth header, not a hardcoded password
    req: FilePathRequest,
    x_executor_secret: Annotated[str, Header()] = "",
) -> dict:
    _check_auth(x_executor_secret)
    ws_root = _workspace_root(req.session_name)
    _validate_path(req.path, ws_root)
    _touch_workspace(ws_root)

    def _body() -> dict:
        try:
            os.makedirs(req.path, exist_ok=True)
            return {"success": True, "path": req.path}
        except Exception as exc:
            return {"error": str(exc)}

    return await _run_file_io(_body)


@app.post("/files/list")
async def files_list(  # nosec B107 — auth header, not a hardcoded password
    req: FilePathRequest,
    x_executor_secret: Annotated[str, Header()] = "",
) -> dict:
    _check_auth(x_executor_secret)
    ws_root = _workspace_root(req.session_name)
    _validate_path(req.path, ws_root)
    _touch_workspace(ws_root)

    def _body() -> dict:
        try:
            items = []
            for name in os.listdir(req.path):
                full = os.path.join(req.path, name)
                items.append(
                    {
                        "name": name,
                        "path": full,
                        "size": os.path.getsize(full),
                        "is_dir": os.path.isdir(full),
                    }
                )
            return {"items": items}
        except FileNotFoundError:
            return {"error": f"Directory not found: {req.path}"}
        except Exception as exc:
            return {"error": str(exc)}

    return await _run_file_io(_body)


@app.post("/files/tree")
async def files_tree(  # nosec B107 — auth header, not a hardcoded password
    req: FileTreeRequest,
    x_executor_secret: Annotated[str, Header()] = "",
) -> dict:
    _check_auth(x_executor_secret)
    ws_root = _workspace_root(req.session_name)
    _validate_path(req.path, ws_root)
    _touch_workspace(ws_root)

    def _body() -> dict:
        if not os.path.isdir(req.path):
            return {
                "path": req.path,
                "tree": "",
                "error": f"Not a directory: {req.path}",
            }

        cmd = ["tree"]
        if req.max_depth is not None and req.max_depth > 0:
            cmd += ["-L", str(req.max_depth)]
        if req.show_hidden:
            cmd.append("-a")
        cmd.append(req.path)

        try:
            result = subprocess.run(cmd, capture_output=True, text=True, check=True)  # nosec
            return {
                "path": req.path,
                "tree": result.stdout,
                "max_depth": req.max_depth,
                "show_hidden": req.show_hidden,
            }
        except subprocess.CalledProcessError as exc:
            return {"path": req.path, "tree": "", "error": exc.stderr}
        except FileNotFoundError:
            return {"path": req.path, "tree": "", "error": "tree command not found"}

    return await _run_file_io(_body)


@app.post("/files/search")
async def files_search(  # nosec B107 — auth header, not a hardcoded password
    req: FileSearchRequest,
    x_executor_secret: Annotated[str, Header()] = "",
) -> list:
    _check_auth(x_executor_secret)
    ws_root = _workspace_root(req.session_name)
    _validate_path(req.directory, ws_root)
    _touch_workspace(ws_root)

    def _body() -> list:
        matches = []
        try:
            pattern = re.compile(req.regex_pattern)
            for root, _, files in os.walk(req.directory):
                for name in files:
                    if pattern.match(name):
                        matches.append({"path": os.path.join(root, name), "name": name})
        except re.error as exc:
            return [{"error": f"Invalid regex: {exc}"}]
        except Exception as exc:
            return [{"error": str(exc)}]
        return matches

    return await _run_file_io(_body)
