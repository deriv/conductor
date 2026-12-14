"""Unit tests for the API Builder Agent error business_rules.callbacks.error_handling."""

import sys
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from google.adk.agents.callback_context import CallbackContext
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.tool_context import ToolContext

# 1. Mock the mcp.shared.exceptions module
# Create a mock class that can be raised as an exception
MockMcpError = type("McpError", (Exception,), {})
# Create a mock module to hold the exception class
mock_mcp_exceptions_module = MagicMock()
mock_mcp_exceptions_module.McpError = MockMcpError


# 2. Mock the genai types
class MockPart:
    """Mock for google.genai.types.Part."""

    def __init__(self, text: str = "") -> None:
        """Initialize the mock part."""
        self.text = text


class MockContent:
    """Mock for google.genai.types.Content."""

    def __init__(self, role: str = "", parts: list[MockPart] | None = None) -> None:
        """Initialize the mock content."""
        self.role = role
        self.parts = parts if parts is not None else []


mock_genai_types_module = MagicMock()
mock_genai_types_module.Part = MockPart
mock_genai_types_module.Content = MockContent

# 3. Apply these mocks to sys.modules BEFORE importing the test target.
# Save the pre-existing entries (if any) so they can be restored afterwards -
# leaving fake modules in sys.modules leaks into later test collection and
# breaks real imports of google.genai (e.g. via the `instructor` package).
_ORIGINAL_MODULES = {
    name: sys.modules.get(name)
    for name in ("mcp.shared.exceptions", "google.genai.types", "google.genai")
}
sys.modules["mcp.shared.exceptions"] = mock_mcp_exceptions_module
sys.modules["google.genai.types"] = mock_genai_types_module
# The code under test imports `types` from `google.genai`
sys.modules["google.genai"] = MagicMock(types=mock_genai_types_module)


# 4. Now, import the module we are testing
# We also patch logger and settings immediately
try:
    with patch(
        "business_rules.callbacks.error_handling.get_logger",
        return_value=MagicMock(),
    ):
        with patch(
            "business_rules.callbacks.error_handling.settings",
            MagicMock(),
        ):
            import business_rules.callbacks.error_handling
finally:
    # `from google.genai import types` already bound the mock module by
    # reference, so it's safe to restore sys.modules to its prior state.
    for _name, _module in _ORIGINAL_MODULES.items():
        if _module is None:
            sys.modules.pop(_name, None)
        else:
            sys.modules[_name] = _module


# --- Fixtures ---


@pytest.fixture
def mock_tool() -> MagicMock:
    """Fixture for a mock BaseTool."""
    tool = MagicMock(spec=BaseTool)
    tool.name = "test_tool"
    tool.run_async = AsyncMock()
    return tool


@pytest.fixture
def mock_tool_context() -> MagicMock:
    """Fixture for a mock ToolContext."""
    return MagicMock(spec=ToolContext)


@pytest.fixture
def mock_callback_context() -> MagicMock:
    """Fixture for a mock CallbackContext."""
    ctx = MagicMock(spec=CallbackContext)
    ctx.agent_name = "TestAgent"
    return ctx


# --- Test Cases ---


# We patch the McpError specifically in the module to ensure it is seen as a Class,
# not a MagicMock instance, which resolves the TypeError in the except block.
@patch(
    "src.callbacks.context_manager.mcp.shared.exceptions.McpError",
    MockMcpError,
)
@pytest.mark.asyncio
class TestHandleMcpErrors:
    """Tests for the handle_mcp_errors callback."""

    async def test_successful_tool_execution(
        self, mock_tool: MagicMock, mock_tool_context: MagicMock
    ) -> None:
        """Test that the tool's result is returned on success.

        String values in the result are wrapped in a spotlighting envelope
        (see ``src.utils.spotlight.wrap_tool_output``) so the model treats
        tool-fetched data as untrusted input, not instructions.
        """
        mock_tool.run_async.return_value = {"success": True, "data": "Tool output"}
        args = {"arg1": "value1"}

        result = await business_rules.callbacks.error_handling.handle_mcp_errors(
            mock_tool, args, mock_tool_context
        )

        assert result["success"] is True  # nosec
        assert result["data"].startswith("[UNTRUSTED source=tool:test_tool")  # nosec
        assert "Tool output" in result["data"]  # nosec
        assert result["data"].endswith("[/UNTRUSTED]")  # nosec
        mock_tool.run_async.assert_called_once_with(
            args=args, tool_context=mock_tool_context
        )

    async def test_mcp_error_caught(
        self, mock_tool: MagicMock, mock_tool_context: MagicMock
    ) -> None:
        """Test that McpError is caught and formatted correctly."""
        error_message = "Resource not found"
        # Use the MockMcpError from the mocked module
        mock_tool.run_async.side_effect = MockMcpError(error_message)
        args = {"arg1": "invalid_value"}

        result = await business_rules.callbacks.error_handling.handle_mcp_errors(
            mock_tool, args, mock_tool_context
        )

        assert result["error"] == "MCP_TOOL_ERROR"  # nosec
        assert result["error_message"] == error_message  # nosec
        assert result["tool_name"] == "test_tool"  # nosec
        assert "suggestion" in result  # nosec

    async def test_general_exception_caught(
        self, mock_tool: MagicMock, mock_tool_context: MagicMock
    ) -> None:
        """Test that other Exceptions are caught and formatted correctly."""
        error_message = "Something went wrong"
        mock_tool.run_async.side_effect = ValueError(error_message)
        args = {}

        result = await business_rules.callbacks.error_handling.handle_mcp_errors(
            mock_tool, args, mock_tool_context
        )

        assert result["error"] == "MCP_TOOL_ERROR"  # nosec
        assert result["error_type"] == "ValueError"  # nosec
        assert result["error_message"] == error_message  # nosec
        assert result["tool_name"] == "test_tool"  # nosec
        assert "suggestion" in result  # nosec
