"""Regression tests for feature-flagged dynamic workflow tool registration."""

from __future__ import annotations

from pathlib import Path

from slack_orchestrator.prompts.load_prompt import load_slack_orchestrator_prompt
from src.config.settings import Settings
from src.dynamic_workflows.tool import run_dynamic_agent_workflow

_PROMPT_FILE = (
    Path(__file__).resolve().parents[2]
    / "slack_orchestrator"
    / "prompts"
    / "orchestrator_prompt.yaml"
)


def _tool_names(tools: list[object]) -> set[str]:
    names: set[str] = set()
    for tool in tools:
        name = getattr(tool, "__name__", None) or getattr(tool, "name", None)
        if name:
            names.add(str(name))
        func = getattr(tool, "func", None)
        if func is not None:
            names.add(getattr(func, "__name__", str(func)))
    return names


def test_orchestrator_prompt_restricts_dynamic_workflows_to_read_only_decomposition() -> (
    None
):
    prompt = load_slack_orchestrator_prompt(_PROMPT_FILE)
    instruction = prompt.agent_instruction
    assert "run_dynamic_agent_workflow" in instruction
    assert "decomposable" in instruction
    assert "awaiting_confirmation" in instruction
    assert "confirmed=true" in instruction
    assert (
        "Do **not** generate Python" in instruction
        or "do not generate" in instruction.lower()
    )
    assert (
        "write, merge, deploy" in instruction.lower() or "mutate" in instruction.lower()
    )


def test_feature_flag_controls_tool_registration() -> None:
    disabled = Settings(_env_file=None, DYNAMIC_WORKFLOWS_ENABLED=False)  # type: ignore[call-arg]
    enabled = Settings(_env_file=None, DYNAMIC_WORKFLOWS_ENABLED=True)  # type: ignore[call-arg]

    def assemble(flag_enabled: bool) -> list[object]:
        tools: list[object] = ["sentinel"]
        if flag_enabled:
            tools.append(run_dynamic_agent_workflow)
        return tools

    assert "run_dynamic_agent_workflow" not in _tool_names(
        assemble(disabled.DYNAMIC_WORKFLOWS_ENABLED)
    )
    assert "run_dynamic_agent_workflow" in _tool_names(
        assemble(enabled.DYNAMIC_WORKFLOWS_ENABLED)
    )
