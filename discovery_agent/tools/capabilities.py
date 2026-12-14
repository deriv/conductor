"""Expose uncommon tools on demand without removing agent capabilities."""

from __future__ import annotations

from google.adk.tools.base_tool import BaseTool
from google.adk.tools.base_toolset import BaseToolset
from google.adk.tools.function_tool import FunctionTool
from google.adk.tools.tool_context import ToolContext

from src.tools.async_offload import offload_sync_tool

_EXPANDED = "_discovery_extended_capabilities"


def enable_discovery_capabilities(tool_context: ToolContext) -> dict:
    """Enable mobile, cloud testing, workflow, and other specialist tools.

    Call whenever the task or a loaded skill needs a tool missing from the
    current list. Tools appear on the next model call, in this session only.
    All normal authorization and tool restrictions still apply.
    """
    tool_context.state[_EXPANDED] = True
    return {"enabled": True, "message": "Specialist tools are available next turn."}


def _as_function_tool(tool: object) -> BaseTool:
    if isinstance(tool, BaseTool):
        wrapped = offload_sync_tool(tool)
        return wrapped if isinstance(wrapped, BaseTool) else FunctionTool(wrapped)
    return FunctionTool(offload_sync_tool(tool))


class DiscoveryCapabilities(BaseToolset):
    """A session-local switch; no schemas for unused specialist tools."""

    def __init__(self, tools: list, factories: list) -> None:
        super().__init__()
        self._use_invocation_cache = False
        self._tools = [_as_function_tool(tool) for tool in tools]
        self._factories = factories
        self._extra = None

    async def get_tools(self, readonly_context=None) -> list[BaseTool]:
        switch = _as_function_tool(enable_discovery_capabilities)
        if readonly_context is None or not readonly_context.state.get(_EXPANDED):
            return [switch]
        if self._extra is None:
            self._extra = [
                tool for factory in self._factories if (tool := factory()) is not None
            ]
        tools = [switch, *self._tools]
        for extra in self._extra:
            if isinstance(extra, BaseToolset):
                tools.extend(await extra.get_tools_with_prefix(readonly_context))
            else:
                tools.append(_as_function_tool(extra))
        return tools

    async def close(self) -> None:
        for extra in self._extra or []:
            if isinstance(extra, BaseToolset):
                await extra.close()
