"""Per-request / per-run structlog context for session-scoped log tracing.

Entrypoints bind lean identity fields via ``bind_log_context``; they clear with
``clear_log_context`` in the same finally as auth/workspace cleanup. Before-tool
paths call ``ensure_log_context`` so mid-run ContextVar drops still leave
``session_id`` on subsequent log lines.
"""

from __future__ import annotations

from typing import Any

import structlog.contextvars

# Allowlist only — never bind tokens, message bodies, or arbitrary kwargs.
_ALLOWED_LOG_CONTEXT_FIELDS: frozenset[str] = frozenset(
    {
        "session_id",
        "user_id",
        "app_name",
        "channel_id",
        "slack_user_id",
        "job_id",
        "run_id",
        "entrypoint",
        "cost_source",
        "workflow",
        "actor_id",
        "actor_label",
    }
)


def _filter_fields(**fields: Any) -> dict[str, Any]:
    """Return allowlisted fields with non-empty values."""
    out: dict[str, Any] = {}
    for key, value in fields.items():
        if key not in _ALLOWED_LOG_CONTEXT_FIELDS:
            continue
        if value is None or value == "":
            continue
        out[key] = value
    return out


def bind_log_context(**fields: Any) -> None:
    """Bind allowlisted identity fields into structlog contextvars."""
    filtered = _filter_fields(**fields)
    if filtered:
        structlog.contextvars.bind_contextvars(**filtered)


def clear_log_context() -> None:
    """Clear all structlog contextvars for the current async context."""
    structlog.contextvars.clear_contextvars()


def ensure_log_context(session_id: str, **fields: Any) -> None:
    """Re-bind ``session_id`` when missing; no-op when already present.

    Used before tools after ADK paths that drop ContextVars. Extra fields are
    only applied when re-binding (not when context is already intact).
    """
    if not session_id:
        return
    current = structlog.contextvars.get_contextvars()
    if current.get("session_id"):
        return
    bind_log_context(session_id=session_id, **fields)
