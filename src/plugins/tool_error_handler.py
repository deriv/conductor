"""Plugin that converts uncaught tool exceptions into a safe error result.

This is a global, runner-level backstop. Individual agents already wrap tool
execution in a try/except via their ``before_tool_callback`` (``handle_mcp_errors``),
but a handful of failure modes can still raise *outside* that callback and crash
the whole run, for example:

- ADK-side argument coercion/validation errors raised before the agent
  ``before_tool_callback`` is invoked;
- bugs inside the before/after tool callback chain itself;
- tool-result serialization failures;
- any agent (current or future) that forgets to register ``handle_mcp_errors``.

``on_tool_error_callback`` fires for every tool error across all agents and
sub-agents registered on the runner. Returning a dict makes ADK use that dict as
the tool response instead of propagating the exception, so the model receives a
recoverable error payload and the agent keeps running.
"""

from __future__ import annotations

import asyncio
from typing import Any

from google.adk.plugins.base_plugin import BasePlugin
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.tool_context import ToolContext

from src.logging import get_logger
from src.utils.log_redact import redact_tool_args

logger = get_logger(__name__)

# Argument keys whose values must never appear in log output. Mirrors the
# redaction list used by the before-tool callbacks so secrets passed as tool
# arguments are never logged when an error is handled.
_SENSITIVE_ARG_KEYS: frozenset[str] = frozenset(
    ["value", "password", "token", "secret", "api_key", "authorization", "auth", "key"]
)


def _redact_args(tool_args: dict[str, Any]) -> dict[str, Any]:
    """Return a copy of *tool_args* with sensitive field values redacted."""
    return redact_tool_args(tool_args, sensitive_keys=_SENSITIVE_ARG_KEYS)


class ToolErrorHandlerPlugin(BasePlugin):
    """Catch any tool exception that escapes an agent's ``before_tool_callback``.

    Returns a structured error dict (matching the shape produced by
    ``handle_mcp_errors``) so the model can reason about the failure and recover,
    rather than letting the exception bubble up and abort the run.
    """

    def __init__(self) -> None:
        super().__init__(name="tool_error_handler")

    async def on_tool_error_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,  # noqa: ARG002
        error: Exception,
    ) -> dict | None:
        """Convert an uncaught tool error into a recoverable error result."""
        # Never swallow cooperative cancellation — let it propagate so timeouts
        # and stop requests still work. (ADK types ``error`` as ``Exception``;
        # this guard is defensive in case a CancelledError reaches here.)
        if isinstance(error, asyncio.CancelledError):
            raise error

        tool_name = getattr(tool, "name", "") or "<unknown>"
        logger.error(
            "tool_error_handler_caught_unhandled_tool_error",
            tool_name=tool_name,
            error_type=type(error).__name__,
            error_message=str(error),
            redact_args=_redact_args(tool_args),
        )

        return {
            "error": "TOOL_EXECUTION_ERROR",
            "error_type": type(error).__name__,
            "error_message": str(error),
            "tool_name": tool_name,
            "suggestion": (
                "The tool raised an unexpected error before its result could be "
                "processed. Check the arguments you provided, then either retry "
                "with corrected input or use a different approach."
            ),
        }
