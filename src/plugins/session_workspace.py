"""Plugin that binds the per-session executor workspace before every tool call.

Production entrypoints (``adk_server.py``) bind the
workspace before each agent run, but that hook is easy to miss when an agent
defines its own ``before_tool_callback`` or when a chained gate runs ahead of
the standard handler. Registering this plugin on the ``Runner`` makes session
binding the default for every tool invocation on server/CLI paths.

Note: plain ``adk web`` does not load Runner plugins — agents must still bind
via ``make_handle_mcp_errors`` or an equivalent ``before_tool_callback``.
"""

from __future__ import annotations

from google.adk.plugins.base_plugin import BasePlugin
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.tool_context import ToolContext

from src.utils.session_workspace import bind_session_workspace_if_unbound


class SessionWorkspacePlugin(BasePlugin):
    """Ensure a session workspace is bound before any tool executes."""

    def __init__(self) -> None:
        super().__init__(name="session_workspace")

    async def before_tool_callback(
        self,
        *,
        tool: BaseTool,  # noqa: ARG002
        tool_args: dict,  # noqa: ARG002
        tool_context: ToolContext,
    ) -> dict | None:
        bind_session_workspace_if_unbound(tool_context.session.id)
        return None
