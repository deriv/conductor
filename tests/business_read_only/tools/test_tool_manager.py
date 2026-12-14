"""Tests for business_read_only.tools.tool_manager."""

from __future__ import annotations

from unittest.mock import patch


def test_get_agent_tools_without_project_id_skips_release_tools() -> None:
    """GoRules is optional: rule reading works from the Supabase index alone."""
    with (
        patch(
            "business_read_only.tools.tool_manager.get_gorules_agent_tools"
        ) as release_tools,
        patch(
            "business_read_only.tools.tool_manager.agent_utilities_bundle",
            return_value=[],
        ),
    ):
        from business_read_only.tools.tool_manager import get_agent_tools

        tools = get_agent_tools(project_id="")

    release_tools.assert_not_called()
    names = {getattr(t, "__name__", None) for t in tools}
    assert "gorules_search_rules" in names  # nosec


def test_get_agent_tools_uses_supabase_backend() -> None:
    with (
        patch(
            "business_read_only.tools.tool_manager.get_gorules_agent_tools",
            return_value=[],
        ),
        patch(
            "business_read_only.tools.tool_manager.agent_utilities_bundle",
            return_value=[],
        ),
    ):
        from business_read_only.tools.tool_manager import get_agent_tools

        tools = get_agent_tools(project_id="proj", storage_scope="gorules")

    names = {getattr(t, "__name__", None) for t in tools}
    assert {
        "gorules_search_rules",
        "gorules_list_files",
        "gorules_query_decision_table",
        "count_items_in_list",
    } <= names  # nosec
    assert not any(n and n.startswith("xano_kb_") for n in names)  # nosec
