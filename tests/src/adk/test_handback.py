"""Tests for specialist handback prompt guidance."""

from src.adk.handback import HANDBACK_PROMPT_TEMPLATE


def test_handback_prompt_searches_then_returns_to_parent() -> None:
    text = HANDBACK_PROMPT_TEMPLATE.format(parent_name="engineer_manager")
    assert "search_agent_capabilities" in text
    assert "never invoke another agent's tools" in text
    assert 'agent_name="engineer_manager"' in text
    assert "without inventing a target" in text
    assert "do not search in that case" in text


def test_handback_prompt_does_not_instruct_direct_foreign_tool_execution() -> None:
    text = HANDBACK_PROMPT_TEMPLATE.format(parent_name="engineer_manager")
    assert "routing hint" in text
    assert "transfer_to_agent" in text
    assert "invoke another agent's tools yourself" in text
