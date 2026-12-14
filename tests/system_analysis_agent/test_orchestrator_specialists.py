"""Incident orchestrator exposes specialists as single-turn sub-agents."""

from google.adk.tools.agent_tool import AgentTool

from system_analysis_agent.agent import _SPECIALISTS, root_agent


def test_specialists_are_single_turn_sub_agents() -> None:
    """ADK wraps mode='single_turn' children as tools and runs them inline."""
    specialist_names = [agent.name for agent in _SPECIALISTS]
    assert [agent.name for agent in root_agent.sub_agents] == specialist_names
    for specialist in root_agent.sub_agents:
        assert specialist.mode == "single_turn"
        assert specialist.disallow_transfer_to_parent is True
        assert specialist.disallow_transfer_to_peers is True

    wrapped = {
        tool.agent.name: tool
        for tool in root_agent.tools
        if isinstance(tool, AgentTool)
    }
    for name in specialist_names:
        assert name in wrapped
        assert type(wrapped[name]).__name__ == "_SingleTurnAgentTool"


def test_only_generic_specialists_are_wired() -> None:
    names = {agent.name for agent in _SPECIALISTS}
    assert names == {
        "incident_io_analyst",
        "traffic_system_analyst",
    }
