"""Tests for api_builder_read_only.tools.tool_manager."""

from __future__ import annotations

from unittest.mock import patch


def test_get_agent_tools_includes_buildship_kb_and_utilities() -> None:
    with patch(
        "api_builder_read_only.tools.tool_manager.agent_utilities_bundle",
        return_value=[],
    ):
        from api_builder_read_only.tools.tool_manager import get_agent_tools

        tools = get_agent_tools(branch="your-service-production")

    tool_names = {getattr(t, "__name__", None) for t in tools}
    assert {
        "buildship_search_workflows",
        "buildship_list_workflows",
        "buildship_get_workflow",
        "get_statistics",
        "search_buildship_documentation",
        "count_items_in_list",
    } <= tool_names  # nosec
    assert not any(n and n.startswith("gorules_") for n in tool_names)  # nosec
