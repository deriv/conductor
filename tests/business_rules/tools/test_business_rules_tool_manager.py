"""Tests for the Business Rules tool manager."""

import sys
from unittest.mock import MagicMock, patch

# Stubbed only long enough to import ``tool_manager`` in isolation; restored
# afterwards so other test modules still see the real ``zen_engine`` module.
_original_zen_engine = sys.modules.get("business_rules.tools.zen_engine")
sys.modules["business_rules.tools.zen_engine"] = MagicMock()

from business_rules.tools import tool_manager as target_module

if _original_zen_engine is None:
    sys.modules.pop("business_rules.tools.zen_engine", None)
else:
    sys.modules["business_rules.tools.zen_engine"] = _original_zen_engine
sys.modules.pop("business_rules.tools.tool_manager", None)


def _tool_name(tool: object) -> str:
    """Comparable name for offloaded FunctionTools, AgentTools, and MagicMocks."""
    name = getattr(tool, "name", None)
    if isinstance(name, str):
        return name
    raw = getattr(tool, "__name__", None)
    if isinstance(raw, str):
        return raw
    mock_name = getattr(tool, "_mock_name", None)
    if isinstance(mock_name, str) and mock_name:
        return mock_name.rsplit(".", 1)[-1]
    return type(tool).__name__


def test_get_agent_tools_returns_expected_write_bundle_order() -> None:
    """Business Rules manager should preserve write bundle order."""
    tools = target_module.get_agent_tools()

    assert [_tool_name(tool) for tool in tools] == [  # nosec
        "clone_repository",
        "switch_branch",
        "create_branch",
        "push_files",
        "create_pull_request",
        "update_pull_request_description",
        "read_text_file",
        "search_files",
        "write_file",
        "edit_file",
        "create_directory",
        "move_file",
        "delete_file",
        "directory_tree",
        "validate_rules_file",
        "validate_project",
        "run_command",
        "search_gorules_documentation",
        "fetch_clickup_task_description",
        "fetch_slack_thread",
        "get_current_date",
        "generate_and_send_chart",
        "generate_and_send_card",
        "generate_pdf_report",
        "slack_research_agent",
    ]


def test_get_agent_tools_handles_logging_gracefully() -> None:
    """Tool manager should not fail if tool-name logging cannot run cleanly."""
    with patch.object(target_module, "logger") as mock_logger:
        tools = target_module.get_agent_tools()

        assert len(tools) == 25  # nosec
    assert mock_logger.info.called or mock_logger.warning.called  # nosec
