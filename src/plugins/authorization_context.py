"""Rehydrate Slack auth context before every tool call.

``set_authorization_context`` runs in the SSE generator task, but delegated
sub-agents and some ADK execution paths can drop the ContextVar while the
bounded LRU store still holds the session auth. Tools then hit
``AUTHZ_STRICT_MODE`` even though the user was authorized at request start.
"""

from __future__ import annotations

from google.adk.plugins.base_plugin import BasePlugin
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.tool_context import ToolContext

from slack_orchestrator.callbacks.authorization_callback import (
    bind_dev_authorization_if_unbound,
    rehydrate_authorization_context,
)
from src.logging import ensure_log_context


class AuthorizationContextPlugin(BasePlugin):
    """Restore authorization ContextVars from the session store when missing."""

    def __init__(self) -> None:
        super().__init__(name="authorization_context")

    async def before_tool_callback(
        self,
        *,
        tool: BaseTool,  # noqa: ARG002
        tool_args: dict,  # noqa: ARG002
        tool_context: ToolContext,
    ) -> dict | None:
        session_id = tool_context.session.id
        rehydrate_authorization_context(session_id)
        # Plain `adk web` never calls set_authorization_context; grant write
        # only when still unbound after rehydrate (no-op when Slack/CI auth exists).
        bind_dev_authorization_if_unbound(session_id)
        # Same drop mode as auth: restore session_id on structlog contextvars
        # when ADK ran the tool in a context that lost the entrypoint bind.
        ensure_log_context(session_id)
        return None
