"""Authorization callback for Slack orchestrator to enforce agent access control."""

import asyncio
import contextvars
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from typing import Any

from google.adk.agents.callback_context import CallbackContext
from google.adk.models.llm_request import LlmRequest
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.tool_context import ToolContext

from src.logging import get_logger
from src.logging.sanitizer import hash_pii
from src.utils.session_workspace import bind_session_workspace_if_unbound

from ..config.settings import settings

logger = get_logger(__name__)

# Server-side allowlist for access_request-level sessions (prompt rules are soft).
_ACCESS_REQUEST_ONLY_TOOLS = frozenset({"create_conductor_access_request"})

# ── Auth context storage ─────────────────────────────────────────────────────
# Primary: per-task ContextVar — the canonical source for the current request.
# The ContextVar is set in the same async task as the tool execution, so it
# is naturally isolated per request with no cross-session leakage.
_auth_context_var: contextvars.ContextVar[dict[str, Any] | None] = (
    contextvars.ContextVar("_auth_context_var", default=None)
)

# Secondary: bounded LRU dict keyed by session_id — used as a fallback when
# the ContextVar has not been set (e.g., in the ADK authorization_callback
# which may be called from a different async context than the generator).
_MAX_STORE_SIZE = 1000

_auth_context_store: OrderedDict[str, dict[str, Any]] = OrderedDict()


def _store_put(session_id: str, ctx: dict[str, Any]) -> None:
    """Insert *ctx* into the bounded LRU store, evicting the oldest entry if full."""
    if session_id in _auth_context_store:
        _auth_context_store.move_to_end(session_id)
    _auth_context_store[session_id] = ctx
    while len(_auth_context_store) > _MAX_STORE_SIZE:
        _auth_context_store.popitem(last=False)


def _store_get(session_id: str) -> dict[str, Any] | None:
    if session_id in _auth_context_store:
        _auth_context_store.move_to_end(session_id)
        return _auth_context_store[session_id]
    return None


def _resolve_auth_store_key(callback_context: CallbackContext | None = None) -> str:
    """Return the LRU key for the current request's authorization context.

    Prefer the ADK session id; fall back to the thread id set by
    ``set_authorization_context`` so callbacks still find per-request auth when
    ``invocation_context.session`` is unavailable (e.g. thread-pool execution).
    """
    session_id: str | None = None
    if callback_context is not None:
        try:
            if hasattr(callback_context, "_invocation_context"):
                invocation_context = callback_context._invocation_context
                if (
                    hasattr(invocation_context, "session")
                    and invocation_context.session
                ):
                    raw_id = invocation_context.session.id
                    if isinstance(raw_id, str) and raw_id:
                        session_id = raw_id
        except (AttributeError, TypeError) as e:
            logger.debug("auth_could_not_retrieve_session_id", error=e)

    return session_id or _current_thread_id_context.get(None) or "default"


# ── Per-request ContextVars ──────────────────────────────────────────────────
_user_email_context: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "_user_email_context", default=None
)

_current_thread_id_context: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "_current_thread_id_context", default=None
)

_channel_id_context: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "_channel_id_context", default=None
)

_slack_user_id_context: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "_slack_user_id_context", default=None
)

_user_message_context: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "_user_message_context", default=None
)


class AgentAuthorizationError(Exception):
    """Exception raised when a user attempts to access an unauthorized agent."""

    pass


def set_authorization_context(
    allowed_agents: list[str] | str,
    user_email: str,
    access_level: str,
    session_id: str | None = None,
    channel_id: str | None = None,
    slack_user_id: str | None = None,
    user_message: str | None = None,
) -> None:
    """Set authorization context for a session.

    Stores auth context in a session-based store that will be retrieved
    by the authorization_callback and stored in callback_context.state.

    Args:
        allowed_agents: List of allowed agent names or "all" for full access
        user_email: User's email address for logging
        access_level: User's access level ("read" or "write")
        session_id: Optional session ID. If not provided, uses a default key.
        channel_id: Optional Slack channel ID. When provided, stored in a
            ContextVar so tools can post to the correct channel without the
            agent having to pass it explicitly.
        slack_user_id: Optional Slack user ID of the human requester (for
            access-request and other Slack-scoped tools).
        user_message: Optional raw user message text for the current turn (used
            to infer access-request requestee from @mentions).

    """
    auth_ctx = {
        "allowed_agents": allowed_agents,
        "user_email": user_email,
        "access_level": access_level,
    }

    # Primary: set in the ContextVar (isolated per async task / coroutine)
    _auth_context_var.set(auth_ctx)

    # Secondary: persist in bounded LRU for cross-context lookups
    key = session_id or "default"
    _store_put(key, auth_ctx)

    _user_email_context.set(user_email)
    if session_id:
        _current_thread_id_context.set(session_id)
    if channel_id:
        _channel_id_context.set(channel_id)
    if slack_user_id:
        _slack_user_id_context.set(slack_user_id)
    if user_message:
        _user_message_context.set(user_message)

    logger.info(
        f"[Auth] Set authorization context (session: {key}): "
        f"user={hash_pii(user_email)}, access_level={access_level}, "
        f"allowed_agents={allowed_agents}"
    )


def rehydrate_authorization_context(session_id: str | None) -> bool:
    """Restore auth ContextVars from the LRU store when the current task lost them.

    Returns True when a context was rehydrated.
    """
    if _auth_context_var.get(None) is not None:
        return False

    key = session_id or _current_thread_id_context.get(None) or "default"
    auth_ctx = _store_get(key)
    if not auth_ctx:
        return False

    _auth_context_var.set(auth_ctx)
    user_email = auth_ctx.get("user_email")
    if user_email:
        _user_email_context.set(user_email)
    if session_id:
        _current_thread_id_context.set(session_id)
    logger.debug("auth_rehydrated_context_from_lru_store", session_id=key)
    return True


def bind_dev_authorization_if_unbound(session_id: str) -> None:
    """Grant write access for plain ``adk web`` when no Slack auth was set.

    Production entrypoints call ``set_authorization_context`` before the agent
    run; this mirrors the session-workspace fallback in ``context_manager``.

    Only active when ``ADK_WEB_DEV_AUTH`` is enabled (the local ``adk-web``
    compose service). Everywhere else a missing context stays unbound so
    ``AUTHZ_STRICT_MODE`` can deny the call instead of silently granting write.
    """
    if not settings.ADK_WEB_DEV_AUTH:
        return
    if _auth_context_var.get(None) is not None:
        return
    if rehydrate_authorization_context(session_id):
        return
    set_authorization_context(
        allowed_agents="all",
        user_email="adk-web-dev@local",
        access_level="write",
        session_id=session_id,
    )


def clear_authorization_context(session_id: str | None = None) -> None:
    """Clear authorization context for a session.

    Args:
        session_id: Optional session ID. If not provided, clears default key.

    """
    _auth_context_var.set(None)
    _user_email_context.set(None)
    _current_thread_id_context.set(None)
    _channel_id_context.set(None)
    _slack_user_id_context.set(None)
    _user_message_context.set(None)

    key = session_id or "default"
    if key in _auth_context_store:
        del _auth_context_store[key]
        logger.debug("auth_cleared_authorization_context_for_session", key=key)


async def _update_langfuse_trace_identity(user_email: str | None) -> None:
    """Restore real per-user attribution on the current Langfuse trace.

    The ADK session is keyed by a *thread-scoped* user id (``thread-{channel_id}``)
    so that every participant in a Slack thread shares one conversation history.
    The OpenInference ADK instrumentor copies that same ``user_id`` into the
    Langfuse trace ``user.id``, which would otherwise lose per-person attribution.

    This overrides the trace ``user.id`` with the real Slack user (email) while
    leaving the ADK session key untouched.  The Langfuse ``session.id`` is set to
    the Slack ``thread_ts`` so that all of a thread's traces group together
    regardless of which participant triggered each run.

    Telemetry failures must never break an agent run, so all errors are swallowed.
    The SDK call is awaited off the loop so it cannot freeze uvicorn, but it
    must finish before authorization continues (do not ``create_task``).
    """
    if not settings.ENABLE_LANGFUSE:
        return
    if not user_email or user_email == "unknown":
        return
    try:

        def _apply() -> None:
            from langfuse import get_client

            get_client().update_current_trace(
                user_id=user_email,
                session_id=get_thread_id_from_context(),
            )

        await asyncio.to_thread(_apply)
    except Exception as e:  # noqa: BLE001 - telemetry must never break a run
        logger.debug("langfuse_trace_user_override_failed", error=e)


async def authorization_callback(
    callback_context: CallbackContext,
    llm_request: LlmRequest,
) -> None:
    """Validate agent access before model invocation.

    This callback intercepts agent transfers and validates that the user
    has permission to access the requested agent. It retrieves authorization
    information from the session-based store and stores it in callback_context.state
    for use by other callbacks.

    Args:
        callback_context: ADK callback context
        llm_request: The LLM request being processed

    Raises:
        AgentAuthorizationError: If user attempts to access unauthorized agent

    """
    # Priority 0: ContextVar — authoritative for the *current* HTTP request.
    # Slack threads share one ADK session across participants; callback_context.state
    # can still hold a prior turn's auth_context, so never prefer state over this.
    auth_ctx = _auth_context_var.get(None)
    if auth_ctx:
        logger.debug("auth_retrieved_auth_context_from_contextvar")

    if auth_ctx is None:
        # Priority 1: forwarded_props (HTTP payload, legacy path)
        forwarded_props = getattr(callback_context, "forwarded_props", None)
        if forwarded_props and isinstance(forwarded_props, dict):
            auth_ctx = forwarded_props.get("authContext")
            if auth_ctx:
                logger.debug("auth_retrieved_auth_context_from_forwarded_props")

    if auth_ctx is None:
        # Priority 2: bounded LRU store keyed by session / thread id
        store_key = _resolve_auth_store_key(callback_context)
        auth_ctx = _store_get(store_key)
        if auth_ctx:
            logger.debug(
                "auth_retrieved_auth_context_from_lru_store_for_session",
                session_id=store_key,
            )
        else:
            logger.debug("auth_no_auth_context_found_for_session", session_id=store_key)

    if auth_ctx is None:
        # Priority 3: session state cache (last resort — may be stale in shared threads).
        # Skip when a per-request store key exists but LRU is empty: another participant
        # may have left access_request state while the current HTTP request already bound
        # fresh auth at /run_sse entry (LRU race) or ContextVar was lost in a worker thread.
        store_key = _resolve_auth_store_key(callback_context)
        stale_state = callback_context.state.get("auth_context")
        if stale_state and store_key == "default":
            auth_ctx = stale_state
            logger.debug("auth_retrieved_auth_context_from_callback_context_state")

    if auth_ctx is not None:
        callback_context.state["auth_context"] = auth_ctx
    else:
        # Shared Slack threads persist callback state across participants. If this
        # request did not resolve fresh auth, drop any cached auth_context so later
        # callbacks (e.g. combined_before_model_callback) cannot reuse a prior user's
        # access_request/write level from session state.
        store_key = _resolve_auth_store_key(callback_context)
        if store_key != "default" and callback_context.state.get("auth_context"):
            del callback_context.state["auth_context"]
            logger.warning(
                "auth_cleared_stale_session_auth_context",
                session_id=store_key,
            )

    if not auth_ctx:
        # No authorization context set - skip authorization (bot not configured for auth)
        # This is expected for requests without auth (e.g., public endpoints)
        return

    allowed_agents = auth_ctx.get("allowed_agents")
    user_email = auth_ctx.get("user_email", "unknown")
    _user_hash = hash_pii(user_email)
    access_level = auth_ctx.get("access_level", "unknown")

    # The ADK session is keyed by a thread-scoped user id so the whole thread
    # shares one history; restore the real Slack user on the Langfuse trace so
    # per-person attribution is preserved despite the shared session key.
    await _update_langfuse_trace_identity(user_email)

    # Get the current agent being invoked
    from src.adk.callback_context import callback_agent

    current_agent = callback_agent(callback_context)
    if not current_agent:
        return

    agent_name = getattr(current_agent, "name", None)
    if not agent_name:
        return

    # Check if user has no allowed agents (empty list) - deny access even to orchestrator
    if isinstance(allowed_agents, list) and len(allowed_agents) == 0:
        logger.warning(
            "auth_user_has_no_allowed_agents_denying_access_to",
            user_hash=_user_hash,
            agent_name=agent_name,
        )
        raise AgentAuthorizationError(
            "Access denied - you are not a member of any authorized groups. "
            "Please contact your administrator for access."
        )

    # Skip the orchestrator itself (only if user has some allowed agents)
    if agent_name == settings.ORCHESTRATOR_AGENT_NAME:
        # Verify user has access to orchestrator if it's in the allowed list
        if allowed_agents != "all":
            orchestrator_auth_name = "slack_orchestrator"
            if (
                isinstance(allowed_agents, list)
                and orchestrator_auth_name not in allowed_agents
            ):
                logger.warning(
                    "auth_user_does_not_have_access_to_orchestrator",
                    user_hash=_user_hash,
                    orchestrator_auth_name=orchestrator_auth_name,
                )
                raise AgentAuthorizationError(
                    "Access denied - you are not authorized to use the orchestrator. "
                    "Please contact your administrator for access."
                )
        return

    # Map internal agent name to authorization name
    auth_agent_name = settings.AGENT_NAME_MAP.get(agent_name, agent_name)

    # If user has full access, allow everything
    if allowed_agents == "all":
        logger.info(
            "auth_user_access_agent_full_access",
            user_hash=_user_hash,
            access_level=access_level,
            auth_agent_name=auth_agent_name,
        )
        return

    # Check if the agent is in the allowed list
    if isinstance(allowed_agents, list):
        if auth_agent_name in allowed_agents:
            logger.info(
                "auth_user_access_agent",
                user_hash=_user_hash,
                access_level=access_level,
                auth_agent_name=auth_agent_name,
            )
            return
        else:
            # User is trying to access an unauthorized agent
            allowed_agents_str = ", ".join(allowed_agents) if allowed_agents else "none"
            error_message = (
                f"Access denied: You have {access_level} access and can only use these agents: {allowed_agents_str}. "
                f"The agent '{auth_agent_name}' requires write access."
            )
            logger.warning(
                "auth_user_access_agent_denied",
                user_hash=_user_hash,
                access_level=access_level,
                auth_agent_name=auth_agent_name,
            )
            raise AgentAuthorizationError(error_message)

    # Default: deny if configuration is unclear
    logger.error(
        "auth_invalid_allowed_agents_configuration_denying_access",
        allowed_agents=allowed_agents,
    )
    raise AgentAuthorizationError(
        "Access denied: Invalid authorization configuration. Please contact administrator."
    )


def check_access_request_tool_allowlist(tool: BaseTool) -> dict[str, str] | None:
    """Block orchestrator tools for users with only ``access_request`` access level."""
    access_level = get_access_level_from_context()
    if access_level != "access_request":
        return None

    tool_name = tool.name
    if tool_name in _ACCESS_REQUEST_ONLY_TOOLS:
        return None

    logger.warning(
        "auth_access_request_tool_blocked",
        tool_name=tool_name,
    )
    return {
        "error": "ACCESS_DENIED",
        "tool_name": tool_name,
        "message": (
            "This tool is not available without Conductor access. "
            "You may only use create_conductor_access_request."
        ),
    }


def make_access_request_tool_gate(
    base_handler: Callable[..., Awaitable[Any]],
) -> Callable[..., Awaitable[Any]]:
    """Run the access_request tool allowlist before the standard before-tool handler."""

    async def chained(
        tool: BaseTool,
        args: dict,
        tool_context: ToolContext,
    ) -> Any:
        bind_session_workspace_if_unbound(tool_context.session.id)
        blocked = check_access_request_tool_allowlist(tool)
        if blocked is not None:
            return blocked
        return await base_handler(tool, args, tool_context)

    return chained


def get_agent_authorization_message(error: AgentAuthorizationError) -> str:
    """Format an authorization error for display to user.

    Args:
        error: The AgentAuthorizationError exception

    Returns:
        Formatted error message for Slack

    """
    return f"🚫 **Authorization Error**\n\n{str(error)}\n\n_If you need access to additional agents, please contact your administrator to be added to the write access group._"


def get_user_email_from_context() -> str | None:
    """Get user email from context variable.

    This function is used by tools that don't have access to callback_context.
    The user_email is set in the same async context where tools execute, so it's
    safe for multi-user scenarios.

    Returns:
        User email if available, None otherwise

    """
    return _user_email_context.get()


def get_thread_id_from_context() -> str | None:
    """Get the current Slack thread ID from context variable.

    This is set to the session_id (Slack thread timestamp) when
    set_authorization_context() is called, making it available to cron tools
    for populating session_key without requiring explicit parameter passing.

    Returns:
        Thread ID (Slack thread_ts) if available, None otherwise

    """
    return _current_thread_id_context.get()


def get_channel_id_from_context() -> str | None:
    """Get the current Slack channel ID from context variable.

    Set on every agent run (via ``set_authorization_context``) so that tools
    which need to post content to Slack can obtain the correct channel without
    the LLM agent having to pass it explicitly.

    Returns:
        Slack channel ID (e.g. ``"C0000000047"``) if available, None otherwise.

    """
    return _channel_id_context.get()


def get_access_level_from_context() -> str | None:
    """Return the current user's access level from the auth ContextVar."""
    ctx = _auth_context_var.get(None)
    if ctx:
        return ctx.get("access_level")
    session_id = _current_thread_id_context.get(None)
    if session_id:
        stored = _store_get(session_id)
        if stored:
            return stored.get("access_level")
    return (_auth_context_store.get("default") or {}).get("access_level")


def get_allowed_agents_from_context() -> list[str] | str | None:
    """Return the current user's ``allowed_agents`` from the auth ContextVar.

    Same lookup order as :func:`get_access_level_from_context`: ContextVar,
    then the session-keyed LRU, then the default LRU slot.
    """
    ctx = _auth_context_var.get(None)
    if ctx:
        return ctx.get("allowed_agents")
    session_id = _current_thread_id_context.get(None)
    if session_id:
        stored = _store_get(session_id)
        if stored:
            return stored.get("allowed_agents")
    return (_auth_context_store.get("default") or {}).get("allowed_agents")


def get_slack_user_id_from_context() -> str | None:
    """Get the Slack user ID of the human who triggered the current agent run.

    Set via ``set_authorization_context`` from the Slack bot's ``authContext``.

    Returns:
        Slack user ID (e.g. ``"U01234567"``) if available, None otherwise.

    """
    return _slack_user_id_context.get()


def get_user_message_from_context() -> str | None:
    """Get the current-turn user message text from context variable."""
    return _user_message_context.get()
