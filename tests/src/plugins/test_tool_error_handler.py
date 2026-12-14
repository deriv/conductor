"""Unit tests for the global tool error handler plugin."""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

import pytest
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.tool_context import ToolContext

from src.plugins.tool_error_handler import (
    _SENSITIVE_ARG_KEYS,
    ToolErrorHandlerPlugin,
    _redact_args,
)

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def plugin() -> ToolErrorHandlerPlugin:
    return ToolErrorHandlerPlugin()


@pytest.fixture
def tool() -> MagicMock:
    mock = MagicMock(spec=BaseTool)
    mock.name = "do_something"
    return mock


@pytest.fixture
def tool_context() -> MagicMock:
    return MagicMock(spec=ToolContext)


# ---------------------------------------------------------------------------
# _redact_args helper
# ---------------------------------------------------------------------------


class TestRedactArgs:
    def test_redacts_env_vars_values(self) -> None:
        redacted = _redact_args(
            {
                "env_vars": {
                    "TESTMU_USERNAME": "bs-user",
                    "TESTMU_ACCESS_KEY": "bs-secret",
                    "NODE_ENV": "test",
                }
            }
        )
        assert redacted["env_vars"] == {  # nosec
            "TESTMU_USERNAME": "<redacted>",
            "TESTMU_ACCESS_KEY": "<redacted>",
            "NODE_ENV": "<redacted>",
        }

    def test_is_case_insensitive(self) -> None:
        redacted = _redact_args({"API_KEY": "secret"})
        assert redacted["API_KEY"] == "<redacted>"  # nosec

    def test_covers_all_documented_sensitive_keys(self) -> None:
        args = dict.fromkeys(_SENSITIVE_ARG_KEYS, "x")
        redacted = _redact_args(args)
        assert all(v == "<redacted>" for v in redacted.values())  # nosec

    def test_redacts_access_key_in_content(self) -> None:
        redacted = _redact_args(
            {"content": "userName: u\naccessKey: secret-value\nbuildName: b\n"}
        )
        assert "secret-value" not in redacted["content"]  # nosec
        assert "accessKey: <redacted>" in redacted["content"]  # nosec
        assert "buildName: b" in redacted["content"]  # nosec


# ---------------------------------------------------------------------------
# on_tool_error_callback — returns a recoverable error dict
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_returns_structured_error_dict(
    plugin: ToolErrorHandlerPlugin,
    tool: MagicMock,
    tool_context: MagicMock,
) -> None:
    result = await plugin.on_tool_error_callback(
        tool=tool,
        tool_args={"foo": "bar"},
        tool_context=tool_context,
        error=ValueError("boom"),
    )

    assert result is not None  # nosec
    assert result["error"] == "TOOL_EXECUTION_ERROR"  # nosec
    assert result["error_type"] == "ValueError"  # nosec
    assert result["error_message"] == "boom"  # nosec
    assert result["tool_name"] == "do_something"  # nosec
    assert "suggestion" in result  # nosec


@pytest.mark.asyncio
async def test_handles_tool_without_name(
    plugin: ToolErrorHandlerPlugin,
    tool_context: MagicMock,
) -> None:
    nameless = MagicMock(spec=BaseTool)
    nameless.name = ""
    result = await plugin.on_tool_error_callback(
        tool=nameless,
        tool_args={},
        tool_context=tool_context,
        error=RuntimeError("kaboom"),
    )
    assert result is not None  # nosec
    assert result["tool_name"] == "<unknown>"  # nosec


# ---------------------------------------------------------------------------
# on_tool_error_callback — cooperative cancellation is never swallowed
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_cancelled_error_propagates(
    plugin: ToolErrorHandlerPlugin,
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


# ---------------------------------------------------------------------------
# Plugin identity
# ---------------------------------------------------------------------------


def test_plugin_name() -> None:
    assert ToolErrorHandlerPlugin().name == "tool_error_handler"  # nosec
