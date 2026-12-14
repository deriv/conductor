"""Tests for the Code Reviewer tool manager."""

import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
# Stubbed only long enough to import ``tool_manager`` in isolation; restored
# afterwards so other test modules still see the real implementation.
_original_vuln_checker = sys.modules.get("code_reviewer.tools.vulnerability_checker")
sys.modules["code_reviewer.tools.vulnerability_checker"] = MagicMock()

from code_reviewer.tools import tool_manager as target_module

if _original_vuln_checker is None:
    sys.modules.pop("code_reviewer.tools.vulnerability_checker", None)
else:
    sys.modules["code_reviewer.tools.vulnerability_checker"] = _original_vuln_checker
sys.modules.pop("code_reviewer.tools.tool_manager", None)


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


def test_get_agent_tools_returns_expected_review_bundle_order() -> None:
    """Code Reviewer manager should preserve review bundle order."""
    tools = target_module.get_agent_tools()

    assert [_tool_name(tool) for tool in tools] == [  # nosec
        "get_pull_request_info",
        "get_pull_request_files",
        "get_pull_request_diff",
        "get_pull_request_comments",
        "get_pull_request_reviews",
        "add_pull_request_comment",
        "review_pull_request",
        "checkout_pull_request",
        "clone_repository",
        "cleanup_repository",
        "read_claude_review_instructions",
        "list_repository_skills",
        "load_repository_skill",
        "load_repository_skill_resource",
        "read_text_file",
        "search_files",
        "read_media_file",
        "get_file_info",
        "list_directory_with_sizes",
        "directory_tree",
        "check_vulnerabilities",
        "fetch_clickup_task_description",
        "fetch_slack_thread",
        "get_current_date",
        "generate_and_send_chart",
        "generate_and_send_card",
        "generate_pdf_report",
        "slack_research_agent",
    ]


def test_get_agent_tools_logs_tool_count() -> None:
    """Reviewer manager should log the configured tool count."""
    with patch.object(target_module, "logger") as mock_logger:
        tools = target_module.get_agent_tools()

    mock_logger.info.assert_called_once()
    mock_logger.info.assert_called_once_with(  # nosec
        "review_agent_tools_configured_total_tools",
        len=len(tools),
    )
