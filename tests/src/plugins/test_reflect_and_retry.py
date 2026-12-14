"""Unit tests for the ReflectAndRetry plugin."""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

import pytest
from google.adk.plugins.reflect_retry_tool_plugin import (
    REFLECT_AND_RETRY_RESPONSE_TYPE,
)
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.tool_context import ToolContext

from src.plugins.reflect_and_retry import ReflectAndRetryPlugin

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def plugin() -> ReflectAndRetryPlugin:
    return ReflectAndRetryPlugin(max_retries=2)


@pytest.fixture
def tool() -> MagicMock:
    mock = MagicMock(spec=BaseTool)
    mock.name = "do_something"
    return mock


@pytest.fixture
def tool_context() -> MagicMock:
    mock = MagicMock(spec=ToolContext)
    mock.invocation_id = "inv-1"
    return mock


# ---------------------------------------------------------------------------
# Construction
# ---------------------------------------------------------------------------


class TestConstruction:
    def test_defaults_are_fail_open(self) -> None:
        plugin = ReflectAndRetryPlugin()
        assert plugin.name == "reflect_and_retry"  # nosec
        assert plugin.max_retries == 3  # nosec
        assert plugin.throw_exception_if_retry_exceeded is False  # nosec


# ---------------------------------------------------------------------------
# extract_error_from_result
# ---------------------------------------------------------------------------


class TestExtractErrorFromResult:
    @pytest.mark.asyncio
    async def test_detects_status_error(
        self,
        plugin: ReflectAndRetryPlugin,
        tool: MagicMock,
        tool_context: MagicMock,
    ) -> None:
        result = {"status": "error", "error": "boom"}
        extracted = await plugin.extract_error_from_result(
            tool=tool, tool_args={}, tool_context=tool_context, result=result
        )
        assert extracted is result  # nosec

    @pytest.mark.asyncio
    async def test_detects_mcp_error_dict(
        self,
        plugin: ReflectAndRetryPlugin,
        tool: MagicMock,
        tool_context: MagicMock,
    ) -> None:
        result = {
            "error": "MCP_TOOL_ERROR",
            "error_message": "not found",
            "tool_name": "do_something",
        }
        extracted = await plugin.extract_error_from_result(
            tool=tool, tool_args={}, tool_context=tool_context, result=result
        )
        assert extracted is result  # nosec

    @pytest.mark.asyncio
    async def test_skips_tainted_turn(
        self,
        plugin: ReflectAndRetryPlugin,
        tool: MagicMock,
        tool_context: MagicMock,
    ) -> None:
        result = {"error": "TAINTED_TURN", "tool_name": "write_file"}
        extracted = await plugin.extract_error_from_result(
            tool=tool, tool_args={}, tool_context=tool_context, result=result
        )
        assert extracted is None  # nosec

    @pytest.mark.asyncio
    async def test_detects_structured_error_object(
        self,
        plugin: ReflectAndRetryPlugin,
        tool: MagicMock,
        tool_context: MagicMock,
    ) -> None:
        # JSON-RPC / MCP shape — must not TypeError on frozenset membership.
        result = {"error": {"code": -32601, "message": "Method not found"}}
        extracted = await plugin.extract_error_from_result(
            tool=tool, tool_args={}, tool_context=tool_context, result=result
        )
        assert extracted is result  # nosec

    @pytest.mark.asyncio
    async def test_ignores_success_dict(
        self,
        plugin: ReflectAndRetryPlugin,
        tool: MagicMock,
        tool_context: MagicMock,
    ) -> None:
        result = {"status": "ok", "data": [1, 2, 3]}
        extracted = await plugin.extract_error_from_result(
            tool=tool, tool_args={}, tool_context=tool_context, result=result
        )
        assert extracted is None  # nosec

    @pytest.mark.asyncio
    async def test_ignores_non_dict(
        self,
        plugin: ReflectAndRetryPlugin,
        tool: MagicMock,
        tool_context: MagicMock,
    ) -> None:
        extracted = await plugin.extract_error_from_result(
            tool=tool, tool_args={}, tool_context=tool_context, result="ok"
        )
        assert extracted is None  # nosec

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "result",
        [
            "Command timed out after 300 seconds",
            "Error: Command is not allowed or failed security validation.",
            "Command failed with exit code 1",
            "Command not found: pnpm",
        ],
    )
    async def test_detects_command_failure_strings(
        self,
        plugin: ReflectAndRetryPlugin,
        tool: MagicMock,
        tool_context: MagicMock,
        result: str,
    ) -> None:
        extracted = await plugin.extract_error_from_result(
            tool=tool, tool_args={}, tool_context=tool_context, result=result
        )
        assert extracted == {"error": "COMMAND_FAILED", "message": result}


# ---------------------------------------------------------------------------
# after_tool / on_tool_error integration
# ---------------------------------------------------------------------------


class TestCallbacks:
    @pytest.mark.asyncio
    async def test_after_tool_returns_reflection_for_soft_error(
        self,
        plugin: ReflectAndRetryPlugin,
        tool: MagicMock,
        tool_context: MagicMock,
    ) -> None:
        result = await plugin.after_tool_callback(
            tool=tool,
            tool_args={"q": "x"},
            tool_context=tool_context,
            result={"error": "MCP_TOOL_ERROR", "error_message": "nope"},
        )
        assert result is not None  # nosec
        assert result["response_type"] == REFLECT_AND_RETRY_RESPONSE_TYPE  # nosec
        assert result["retry_count"] == 1  # nosec
        assert "Reflection Guidance" in result["reflection_guidance"]  # nosec

    @pytest.mark.asyncio
    async def test_max_retries_returns_guidance_without_raising(
        self,
        plugin: ReflectAndRetryPlugin,
        tool: MagicMock,
        tool_context: MagicMock,
    ) -> None:
        soft_error = {"error": "MCP_TOOL_ERROR", "error_message": "nope"}
        for _ in range(plugin.max_retries):
            await plugin.after_tool_callback(
                tool=tool,
                tool_args={},
                tool_context=tool_context,
                result=soft_error,
            )

        final = await plugin.after_tool_callback(
            tool=tool,
            tool_args={},
            tool_context=tool_context,
            result=soft_error,
        )
        assert final is not None  # nosec
        assert final["response_type"] == REFLECT_AND_RETRY_RESPONSE_TYPE  # nosec
        assert "retry limit has been exceeded" in final["reflection_guidance"]  # nosec

    @pytest.mark.asyncio
    async def test_on_tool_error_returns_reflection(
        self,
        plugin: ReflectAndRetryPlugin,
        tool: MagicMock,
        tool_context: MagicMock,
    ) -> None:
        result = await plugin.on_tool_error_callback(
            tool=tool,
            tool_args={},
            tool_context=tool_context,
            error=ValueError("boom"),
        )
        assert result is not None  # nosec
        assert result["response_type"] == REFLECT_AND_RETRY_RESPONSE_TYPE  # nosec
        assert result["error_type"] == "ValueError"  # nosec

    @pytest.mark.asyncio
    async def test_cancelled_error_propagates(
        self,
        plugin: ReflectAndRetryPlugin,
        tool: MagicMock,
        tool_context: MagicMock,
    ) -> None:
        with pytest.raises(asyncio.CancelledError):
            await plugin.on_tool_error_callback(
                tool=tool,
                tool_args={},
                tool_context=tool_context,
                error=asyncio.CancelledError(),
            )
