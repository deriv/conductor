"""Tests for the shared AgentPrompt schema in src/agents/schemas.py."""

import pytest
from pydantic import ValidationError

from src.agents.schemas import AgentPrompt

VALID_DATA = {
    "agent_name": "test_agent",
    "agent_description": "A test agent.",
    "agent_instruction": "Do the thing.",
}


def test_agent_prompt_accepts_valid_data() -> None:
    """AgentPrompt is constructed successfully from valid data."""
    prompt = AgentPrompt(**VALID_DATA)

    assert prompt.agent_name == "test_agent"  # nosec
    assert prompt.agent_description == "A test agent."  # nosec
    assert prompt.agent_instruction == "Do the thing."  # nosec


@pytest.mark.parametrize(
    "missing_field", ["agent_name", "agent_description", "agent_instruction"]
)
def test_agent_prompt_rejects_missing_required_field(missing_field: str) -> None:
    """AgentPrompt raises ValidationError when any required field is absent."""
    data = {k: v for k, v in VALID_DATA.items() if k != missing_field}

    with pytest.raises(ValidationError) as exc_info:
        AgentPrompt(**data)

    assert missing_field in str(exc_info.value)  # nosec


def test_agent_prompt_rejects_empty_strings() -> None:
    """AgentPrompt raises ValidationError when required string fields are empty."""
    with pytest.raises(ValidationError):
        AgentPrompt(agent_name="", agent_description="", agent_instruction="")


def test_agent_prompt_is_single_source_of_truth() -> None:
    """Every per-agent schemas.py re-exports the exact same AgentPrompt class."""
    from business_rules.prompts.schemas import AgentPrompt as BR
    from discovery_agent.prompts.schemas import AgentPrompt as DA
    from spec_agent.prompts.schemas import AgentPrompt as SA

    assert BR is AgentPrompt  # nosec
    assert DA is AgentPrompt  # nosec
    assert SA is AgentPrompt  # nosec


def test_slack_orchestrator_agent_prompt_extends_base() -> None:
    """slack_orchestrator AgentPrompt is a subclass of the shared base."""
    from slack_orchestrator.prompts.load_prompt import AgentPrompt as OrchestratorPrompt

    assert issubclass(OrchestratorPrompt, AgentPrompt)  # nosec

    # Extra fields default to None when not provided.
    prompt = OrchestratorPrompt(**VALID_DATA)
    assert prompt.agent_name == "test_agent"  # nosec
    assert prompt.read_only_intro is None  # nosec
