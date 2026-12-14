"""Regression test: large-output agents must set an explicit output-token ceiling.

Guards against silently falling back to ``ANTHROPIC_AGENT_DEFAULT_MAX_TOKENS``
(32,678), which is too low for agents whose turns routinely include extended
thinking, tool-call narration, and a long final answer (PR descriptions, code
diffs, incident/security reports) — and previously caused those agent turns to
truncate with no visible text, surfacing as the Slack/cron "No response from
agent" fallback on every turn.

Mirrors the existing ``tests/spec_agent/test_agent.py`` /
``tests/spec_coder_agent/test_agent.py`` pattern, parametrized across every
agent that was migrated from the silent default to
``settings.ANTHROPIC_AGENT_LARGE_OUTPUT_MAX_TOKENS``.
"""

from __future__ import annotations

import importlib

import pytest

from src.config.settings import settings

# (import path, attribute name holding the built ``Agent``/``LlmAgent``).
_AGENT_MODULES: list[tuple[str, str]] = [
    ("issue_to_pr_agent.agent", "root_agent"),
    ("code_reviewer.agent", "root_agent"),
    ("system_analysis_agent.agent", "root_agent"),
    # Leaf agent built via system_analysis_agent/agents/agent_factory.py —
    # representative of every analyst the shared factory produces.
    (
        "system_analysis_agent.agents.traffic_system_analyst",
        "traffic_system_analyst",
    ),
    ("business_rules.agent", "root_agent"),
    ("api_builder.agent", "root_agent"),
    ("security_reviewer.agent", "root_agent"),
    ("slack_research_agent.agent", "root_agent"),
    ("github_project_agent.agent", "root_agent"),
    ("release_automation_agent.agent", "root_agent"),
    ("slack_orchestrator.agent", "root_agent"),
]


@pytest.mark.parametrize("module_path, attr_name", _AGENT_MODULES)
def test_agent_max_tokens_matches_large_output_setting(
    module_path: str, attr_name: str
) -> None:
    """The model's max_tokens comes from settings, not the low global default."""
    agent = getattr(importlib.import_module(module_path), attr_name)

    max_tokens = agent.model._additional_args["max_tokens"]  # noqa: SLF001

    assert max_tokens == settings.ANTHROPIC_AGENT_LARGE_OUTPUT_MAX_TOKENS  # nosec
    assert max_tokens > settings.ANTHROPIC_AGENT_DEFAULT_MAX_TOKENS  # nosec
