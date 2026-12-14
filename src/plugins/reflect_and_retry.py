"""Reflect-and-retry plugin tuned for this repo's soft tool-error shapes.

ADK's stock ``ReflectAndRetryToolPlugin`` only reacts to raised exceptions by
default. Most tool failures here are caught earlier (``handle_mcp_errors``,
``ToolErrorHandlerPlugin``) and returned as dicts like
``{"error": "MCP_TOOL_ERROR", ...}`` or ``{"status": "error", ...}``. Without
``extract_error_from_result``, those failures never trigger reflection.

``throw_exception_if_retry_exceeded`` is forced off: after max retries the
plugin returns final guidance instead of re-raising. Re-raising a soft-error
dict is invalid (not a ``BaseException``), and re-raising a real exception
from inside a plugin callback is wrapped as ``RuntimeError`` by ADK's
``PluginManager`` — which would bypass ``ToolErrorHandlerPlugin`` and crash
the run.
"""

from __future__ import annotations

import asyncio
from typing import Any

from google.adk.plugins import ReflectAndRetryToolPlugin
from google.adk.plugins.reflect_retry_tool_plugin import TrackingScope
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.tool_context import ToolContext

from src.tools.command_line_allowed_paths import command_failed

# Security / policy failures — reflecting and counting them against the tool
# would punish the wrong call and cannot be fixed by a corrected retry.
_NON_RETRYABLE_ERROR_CODES: frozenset[str] = frozenset({"TAINTED_TURN"})


class ReflectAndRetryPlugin(ReflectAndRetryToolPlugin):
    """ReflectAndRetry with soft-error detection and fail-open max-retry behavior."""

    def __init__(
        self,
        *,
        max_retries: int = 3,
        tracking_scope: TrackingScope = TrackingScope.INVOCATION,
    ) -> None:
        super().__init__(
            name="reflect_and_retry",
            max_retries=max_retries,
            throw_exception_if_retry_exceeded=False,
            tracking_scope=tracking_scope,
        )

    async def on_tool_error_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
        error: Exception,
    ) -> dict[str, Any] | None:
        # Never swallow cooperative cancellation — let it propagate so timeouts
        # and stop requests still work. (ADK types ``error`` as ``Exception``;
        # CancelledError is BaseException since 3.8 — this guard is defensive
        # in case one reaches here anyway.)
        if isinstance(error, asyncio.CancelledError):
            raise error
        return await super().on_tool_error_callback(
            tool=tool,
            tool_args=tool_args,
            tool_context=tool_context,
            error=error,
        )

    async def extract_error_from_result(
        self,
        *,
        tool: BaseTool,  # noqa: ARG002
        tool_args: dict[str, Any],  # noqa: ARG002
        tool_context: ToolContext,  # noqa: ARG002
        result: Any,
    ) -> dict[str, Any] | None:
        """Treat this repo's structured and command-string errors as retryable."""
        if isinstance(result, str):
            if command_failed(result):
                return {"error": "COMMAND_FAILED", "message": result}
            return None
        if not isinstance(result, dict):
            return None

        if result.get("status") == "error":
            return result

        error = result.get("error")
        if not error:
            return None
        # Membership check is str-only — MCP/JSON-RPC tools can return
        # {"error": {"code": ..., "message": ...}}; a bare `in` frozenset
        # raises TypeError on unhashable values and would crash the run.
        if isinstance(error, str) and error in _NON_RETRYABLE_ERROR_CODES:
            return None
        return result
