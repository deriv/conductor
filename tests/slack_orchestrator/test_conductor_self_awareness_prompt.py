"""Ensure Conductor self-awareness identity is loaded into the orchestrator prompt."""

from pathlib import Path

from slack_orchestrator.prompts.load_prompt import load_slack_orchestrator_prompt

_PROMPT_FILE = (
    Path(__file__).resolve().parents[2]
    / "slack_orchestrator"
    / "prompts"
    / "orchestrator_prompt.yaml"
)


def test_orchestrator_prompt_injects_conductor_identity() -> None:
    prompt = load_slack_orchestrator_prompt(_PROMPT_FILE)

    instruction = prompt.agent_instruction
    assert "{CONDUCTOR_IDENTITY}" not in instruction  # nosec
    assert "Conductor’s Engineer Manager" in instruction  # nosec
    assert "Conductor" in instruction  # nosec
    assert "Conductor self-awareness / meta" in instruction  # nosec
    assert "Social / greeting / light banter" in instruction  # nosec


def test_orchestrator_prompt_includes_warm_slack_voice_markers() -> None:
    prompt = load_slack_orchestrator_prompt(_PROMPT_FILE)
    instruction = prompt.agent_instruction

    assert "**Voice:**" in instruction  # nosec
    assert "Social / greeting / light banter" in instruction  # nosec
    assert "Invite-only" in instruction  # nosec
    assert "message_ts" in instruction  # nosec
    assert "Do **not** invent a whitelist" in instruction or (  # nosec
        "Do not invent a whitelist" in instruction
    )


def test_read_only_intro_includes_conductor_identity() -> None:
    prompt = load_slack_orchestrator_prompt(_PROMPT_FILE)

    intro = prompt.read_only_intro or ""
    assert "{CONDUCTOR_IDENTITY}" not in intro  # nosec
    assert "Conductor’s Engineer Manager" in intro  # nosec
    assert "Conductor" in intro  # nosec
    assert "**Voice:**" in intro  # nosec

    delegation = prompt.read_only_delegation_protocol or ""
    assert "Conductor self-awareness / meta" in delegation  # nosec
    assert "Social / greeting / light banter" in delegation  # nosec


def test_orchestrator_prompt_routes_when_user_names_agent() -> None:
    """Named-agent requests skip plan + confirmation and route immediately."""
    prompt = load_slack_orchestrator_prompt(_PROMPT_FILE)
    instruction = prompt.agent_instruction

    assert "Explicit agent named by the user" in instruction  # nosec
    assert "no confirmation" in instruction.lower()  # nosec
    assert "Route this to discovery_agent" in instruction  # nosec

    read_only_delegation = prompt.read_only_delegation_protocol or ""
    assert "Explicit agent named by the user" in read_only_delegation  # nosec

    read_only_workflow = prompt.read_only_mandatory_workflow or ""
    assert "user already named the target agent" in read_only_workflow  # nosec
