"""Tests for SanitizedMCPToolset helpers."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from src.tools.sanitized_mcp import SanitizedMCPToolset, _unwrap_nested_tool_args


class TestUnwrapNestedToolArgs:
    def test_flat_args_unchanged(self) -> None:
        args = {"platformType": "desktop", "desiredURL": "https://example.com"}
        assert _unwrap_nested_tool_args(args) == args  # nosec

    def test_single_nested_args_unwrapped(self) -> None:
        inner = {"platformType": "desktop", "desiredURL": "https://example.com"}
        assert _unwrap_nested_tool_args({"args": inner}) == inner  # nosec

    def test_double_nested_args_unwrapped(self) -> None:
        inner = {"platformType": "desktop"}
        assert _unwrap_nested_tool_args({"args": {"args": inner}}) == inner  # nosec

    def test_args_key_with_siblings_not_unwrapped(self) -> None:
        args = {"args": {"platformType": "desktop"}, "other": 1}
        assert _unwrap_nested_tool_args(args) == args  # nosec

    @pytest.mark.asyncio
    async def test_wrap_tool_run_async_unwraps_before_delegate(self) -> None:
        toolset = object.__new__(SanitizedMCPToolset)
        tool = MagicMock()
        tool.name = "setupTestMuAutomateTests"
        original_run = AsyncMock(return_value="ok")
        tool.run_async = original_run

        toolset._wrap_tool_run_async(tool)

        result = await tool.run_async(
            args={"args": {"platformType": "desktop"}},
            tool_context=None,
        )

        assert result == "ok"  # nosec
        original_run.assert_awaited_once_with(
            args={"platformType": "desktop"},
            tool_context=None,
        )


@pytest.mark.asyncio
async def test_retrying_toolset_returns_typed_unavailable_tool() -> None:
    from src.tools.sanitized_mcp import RetryingSanitizedMCPToolSet

    toolset = object.__new__(RetryingSanitizedMCPToolSet)
    toolset._max_retries = 0
    toolset._mcp_session_manager = MagicMock()
    toolset._mcp_session_manager.close = AsyncMock()

    async def _fail(_readonly_context=None):  # noqa: ANN001
        raise TimeoutError("sse hang")

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(
            "src.tools.sanitized_mcp.SanitizedMCPToolset.get_tools",
            _fail,
        )
        tools = await RetryingSanitizedMCPToolSet.get_tools(toolset)

    assert len(tools) == 1  # nosec
    assert "mcp_tools_unavailable" in getattr(tools[0], "name", "")  # nosec
