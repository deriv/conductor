"""Per-session workspace tracking for the code executor service.

The code-executor service owns the workspace volume and manages directory
creation, lifecycle, and idle reaping.  This module only tracks the session
name / workspace root path in a ContextVar so that command and filesystem
validators can confine path checks to the session's prefix without needing
access to the executor's filesystem.

When no workspace is bound (background tasks, cron jobs) every consumer
falls back to its previous allow-list behaviour.
"""

import contextvars
import hashlib
import os
import re

from src.config.settings import settings
from src.logging import get_logger

logger = get_logger(__name__)

_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")

# (session_name, workspace_root) for the request currently being served.
_session_ctx: contextvars.ContextVar[tuple[str, str] | None] = contextvars.ContextVar(
    "session_workspace", default=None
)


def _workspace_base() -> str:
    return os.path.join(settings.CODE_EXECUTOR_WORKSPACE_PATH, "exec")


def _safe_session_name(session_id: str) -> str:
    """Return a filesystem-safe directory name for *session_id*."""
    if _SESSION_ID_RE.match(session_id or ""):
        return session_id
    return hashlib.sha256((session_id or "").encode()).hexdigest()[:32]


def current_session_workspace() -> str | None:
    """Return the workspace root path bound to the current request, if any.

    The path exists on the code-executor service's volume, not locally.  Use
    it only for prefix-based path validation (string comparison), not for
    local filesystem access.
    """
    entry = _session_ctx.get()
    return entry[1] if entry else None


def current_session_name() -> str | None:
    """Return the filesystem-safe session name bound to the current request."""
    entry = _session_ctx.get()
    return entry[0] if entry else None


def bind_session_workspace_if_unbound(session_id: str) -> str | None:
    """Bind a session workspace when none is set for the current request.

    Returns the workspace root when a bind was performed, or ``None`` when a
    workspace was already bound or binding failed. Safe to call from every
    ``before_tool_callback`` — explicit server-side binds win over this fallback.
    """
    if current_session_workspace() is not None:
        return None
    try:
        return bind_session_workspace(session_id)
    except Exception as exc:  # noqa: BLE001
        logger.debug("fallback_session_workspace_bind_failed", error=str(exc))
        return None


def bind_session_workspace(session_id: str) -> str:
    """Bind the per-session workspace path to this request context.

    When ``CODE_EXECUTOR_URL`` is set, the directory is *not* created locally —
    the code-executor service creates it on its volume on first use, and the
    returned path is used only for path-prefix validation. conductor-server's root
    filesystem is read-only and does not mount ``/workspace``; mkdir there
    raises ``EROFS`` and left the session unbound.

    When the executor URL is empty (local tests), the workspace is created on
    the host so local shell/filesystem tools can use it.
    """
    name = _safe_session_name(session_id)
    root = os.path.join(_workspace_base(), name)
    if not settings.CODE_EXECUTOR_URL:
        os.makedirs(root, exist_ok=True)
    _session_ctx.set((name, root))
    logger.info("session_workspace_bound", session=name, root=root)
    return root


def release_session_workspace() -> None:
    """Unbind the workspace from this request context."""
    entry = _session_ctx.get()
    if entry is None:
        return
    name, _ = entry
    _session_ctx.set(None)
    logger.debug("session_workspace_released", session=name)


def start_reaper() -> None:
    """No-op: workspace reaping is handled by the code-executor service."""
