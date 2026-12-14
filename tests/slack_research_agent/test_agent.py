"""Tests for the read-only slack_research_agent and its wiring as a shared AgentTool."""

from __future__ import annotations


def _tool_name(tool) -> str | None:
    return getattr(tool, "name", None) or getattr(tool, "__name__", None)


def test_slack_research_agent_builds_with_expected_name() -> None:
    """The agent should build via the shared factory using the prompt's name."""
    from slack_research_agent.agent import root_agent

    assert root_agent is not None
    assert root_agent.name == "slack_research_agent"


def test_slack_research_agent_has_readonly_tools_only() -> None:
    """It must carry the read-only Slack toolkit (plus the injected thread
    reader) and none of the write tools — no send, schedule, react, canvas
    write, or file upload."""
    from slack_research_agent.agent import root_agent

    tool_names = {_tool_name(tool) for tool in root_agent.tools}

    # Read-only Phase 1 tools present. slack_search_channels is feature-flagged
    # off by default (SLACK_SEARCH_CHANNELS_ENABLED), so it is not expected here.
    assert {
        "slack_search_users",
        "slack_read_user_profile",
        "slack_list_channel_members",
        "slack_read_file",
        "slack_describe_image",
        "slack_read_channel",
    } <= tool_names
    assert "slack_search_channels" not in tool_names
    # fetch_slack_thread is injected by the factory (include_slack_thread_block).
    assert "fetch_slack_thread" in tool_names
    # AgentTool-wrapped research agent cannot transfer, so no capability search.
    assert "search_agent_capabilities" not in tool_names

    forbidden = {
        "slack_send_message",
        "slack_schedule_message",
        "slack_add_reaction",
        "slack_create_canvas",
        "slack_update_canvas",
        "post_file_to_slack",
    }
    assert not (forbidden & tool_names)


def test_agent_utilities_bundle_exposes_slack_research_agent_tool() -> None:
    """Every agent using agent_utilities_bundle gets the research agent as an AgentTool."""
    from google.adk.tools.agent_tool import AgentTool

    from src.tools.bundles import agent_utilities_bundle

    bundle = agent_utilities_bundle()
    research_tools = [
        tool
        for tool in bundle
        if isinstance(tool, AgentTool) and tool.agent.name == "slack_research_agent"
    ]
    assert len(research_tools) == 1
