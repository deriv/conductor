"""Tool-level authorization for write-capable tools.

Every write-capable tool calls ``check_write_access()`` at the top of its
body, or uses the ``@require_access`` decorator.  The check runs at call
time, inside the async / sync context where the ContextVars set by
``set_authorization_context`` are in scope.

This closes the "the agent read a malicious README and then called
``push_files``" attack class because the tool refuses even if the model
was tricked into issuing the call.

The guard is a no-op when no auth context is set (dev / unit-test mode),
so existing tests do not need to be updated.
"""

from __future__ import annotations

import asyncio
import functools
from collections.abc import Callable
from typing import Any, Literal

from src.logging import get_logger
from src.utils.ephemeral_tooling_paths import (
    ephemeral_tooling_paths_only,
    extract_tool_paths_from_kwargs,
)

logger = get_logger(__name__)


class AgentAuthorizationError(Exception):
    """Raised when a tool call is denied due to insufficient access level."""


# Shown when a write tool runs with no authorization context. Points local
# users at the scoped adk-web switch rather than at disabling strict mode,
# which would also loosen any shared server reading the same .env.
_NO_CONTEXT_HINT = (
    "Running the local `adk web` UI? Start it with ADK_WEB_DEV_AUTH=true "
    "(see README). In Slack, ask an admin to add you to CONDUCTOR_WRITE_USERS."
)


def _get_access_level() -> str | None:
    """Return the current access level from the ContextVar, or None if not set."""
    try:
        from slack_orchestrator.callbacks.authorization_callback import (
            _auth_context_var,
        )

        ctx = _auth_context_var.get(None)
        if ctx:
            return ctx.get("access_level")

        # Fallback to the LRU store via the thread-id ContextVar
        from slack_orchestrator.callbacks.authorization_callback import (
            _auth_context_store,
            _current_thread_id_context,
        )

        session_id = _current_thread_id_context.get(None)
        if session_id and session_id in _auth_context_store:
            return _auth_context_store[session_id].get("access_level")
        return (_auth_context_store.get("default") or {}).get("access_level")
    except ImportError:
        return None


def _is_strict_mode() -> bool:
    """Return True when authorization should fail closed with no context set.

    Reads ``settings.AUTHZ_STRICT_MODE``.  Defaults to True; can be disabled
    by setting ``AUTHZ_STRICT_MODE=false`` in the environment (dev / test only).
    """
    try:
        from src.config.settings import settings

        return bool(settings.AUTHZ_STRICT_MODE)
    except Exception:
        return True  # safe default


def _ephemeral_tooling_write_permitted(paths: list[str]) -> bool:
    """Read-level (or missing strict context) may write ephemeral scaffolding paths."""
    if not ephemeral_tooling_paths_only(paths):
        return False
    current_level = _get_access_level()
    if current_level is None:
        return True  # ponytail: strict mode still allows /tmp/testmu-* only
    return current_level in ("read", "write")


def check_write_access(
    tool_name: str = "tool",
    *,
    paths: list[str] | None = None,
) -> None:
    """Raise :class:`AgentAuthorizationError` if the caller lacks write access.

    Call this at the very top of any synchronous write-capable tool function.
    For async tools prefer the ``@require_access`` decorator.

    Args:
        tool_name: Human-readable name used in the error message.
        paths: Optional filesystem paths targeted by the tool. Writes confined
            to ephemeral TestMu or session-workspace paths are allowed
            for read-level callers.

    Raises:
        AgentAuthorizationError: When the caller's access level is not ``"write"``.

    """
    if paths and _ephemeral_tooling_write_permitted(paths):
        return

    current_level = _get_access_level()
    if current_level is None:
        if _is_strict_mode():
            raise AgentAuthorizationError(
                f"Tool '{tool_name}' requires write access but no authorization "
                f"context is set.  {_NO_CONTEXT_HINT}"
            )
        return  # Non-strict mode only — dev/test environments
    if current_level != "write":
        raise AgentAuthorizationError(
            f"Tool '{tool_name}' requires write access but "
            f"caller has access_level='{current_level}'"
        )


def _access_permitted(current_level: str, required_level: str) -> bool:
    """Return True when *current_level* satisfies *required_level*."""
    if current_level == "none":
        return False
    if required_level == "write":
        return current_level == "write"
    if required_level == "read":
        return current_level in ("read", "write")
    if required_level == "access_request":
        return current_level in ("access_request", "read", "write")
    return False


def require_access(
    level: Literal["read", "write", "access_request"] = "write",
) -> Callable:
    """Decorator that enforces a minimum access level.

    Supports both async and sync functions.  When the resolved access level
    is below the required *level*, :class:`AgentAuthorizationError` is raised.

    The decorator is a no-op when no auth context is set.

    Args:
        level: Minimum required access level (``"read"``, ``"write"``, or
            ``"access_request"``).  ``"access_request"`` is distinct from
            ``"read"`` — callers with only ``access_request`` may use
            access-request tools but not general read-level tools.

    Returns:
        Decorator that wraps the target function.

    """

    def decorator(fn: Callable) -> Callable:
        if asyncio.iscoroutinefunction(fn):

            @functools.wraps(fn)
            async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
                tool_paths = extract_tool_paths_from_kwargs(kwargs)
                if (
                    level == "write"
                    and tool_paths
                    and _ephemeral_tooling_write_permitted(tool_paths)
                ):
                    return await fn(*args, **kwargs)

                current_level = _get_access_level()
                if current_level is None:
                    if _is_strict_mode():
                        raise AgentAuthorizationError(
                            f"Tool '{fn.__name__}' requires {level} access but no "
                            f"authorization context is set.  {_NO_CONTEXT_HINT}"
                        )
                    return await fn(*args, **kwargs)
                if not _access_permitted(current_level, level):
                    raise AgentAuthorizationError(
                        f"Tool '{fn.__name__}' requires {level} access but "
                        f"caller has access_level='{current_level}'"
                    )
                return await fn(*args, **kwargs)

            return async_wrapper
        else:

            @functools.wraps(fn)
            def sync_wrapper(*args: Any, **kwargs: Any) -> Any:
                tool_paths = extract_tool_paths_from_kwargs(kwargs)
                if (
                    level == "write"
                    and tool_paths
                    and _ephemeral_tooling_write_permitted(tool_paths)
                ):
                    return fn(*args, **kwargs)

                current_level = _get_access_level()
                if current_level is None:
                    if _is_strict_mode():
                        raise AgentAuthorizationError(
                            f"Tool '{fn.__name__}' requires {level} access but no "
                            f"authorization context is set.  {_NO_CONTEXT_HINT}"
                        )
                    return fn(*args, **kwargs)
                if not _access_permitted(current_level, level):
                    raise AgentAuthorizationError(
                        f"Tool '{fn.__name__}' requires {level} access but "
                        f"caller has access_level='{current_level}'"
                    )
                return fn(*args, **kwargs)

            return sync_wrapper

    return decorator
