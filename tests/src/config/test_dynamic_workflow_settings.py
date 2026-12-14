"""Tests for dynamic workflow settings."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from src.config.settings import Settings


def _settings(**overrides) -> Settings:
    return Settings(_env_file=None, **overrides)  # type: ignore[call-arg]


def test_dynamic_workflows_are_enabled_with_read_only_specialists() -> None:
    settings = _settings()

    assert settings.DYNAMIC_WORKFLOWS_ENABLED is True
    assert settings.DYNAMIC_WORKFLOWS_ALLOWED_AGENT_IDS == [
        "api_builder_readonly_agent",
        "bughunt_agent",
        "business_rules_readonly_agent",
        "system_analysis_agent",
    ]
    assert settings.DYNAMIC_WORKFLOWS_MAX_NODES == 8
    assert settings.DYNAMIC_WORKFLOWS_MAX_DEPTH == 4
    assert settings.DYNAMIC_WORKFLOWS_MAX_INSTRUCTION_CHARS == 4_000
    assert settings.DYNAMIC_WORKFLOWS_MAX_DEPENDENCY_INPUT_CHARS == 40_000
    assert settings.DYNAMIC_WORKFLOWS_MAX_PARALLELISM == 4
    assert settings.DYNAMIC_WORKFLOWS_MAX_PLANNING_ATTEMPTS == 2
    assert settings.DYNAMIC_WORKFLOWS_MAX_RUNTIME_SECONDS == 900


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("DYNAMIC_WORKFLOWS_MAX_NODES", 0),
        ("DYNAMIC_WORKFLOWS_MAX_DEPTH", 0),
        ("DYNAMIC_WORKFLOWS_MAX_INSTRUCTION_CHARS", 0),
        ("DYNAMIC_WORKFLOWS_MAX_DEPENDENCY_INPUT_CHARS", 0),
        ("DYNAMIC_WORKFLOWS_MAX_PARALLELISM", 0),
        ("DYNAMIC_WORKFLOWS_MAX_PLANNING_ATTEMPTS", 0),
        ("DYNAMIC_WORKFLOWS_MAX_RUNTIME_SECONDS", 0),
        ("DYNAMIC_WORKFLOWS_MAX_NODES", -1),
        ("DYNAMIC_WORKFLOWS_MAX_PARALLELISM", -3),
    ],
)
def test_dynamic_workflow_limits_reject_non_positive_bounds(
    field: str, value: int
) -> None:
    with pytest.raises(ValidationError):
        _settings(**{field: value})


def test_dynamic_workflow_allowlist_accepts_agent_ids() -> None:
    settings = _settings(DYNAMIC_WORKFLOWS_ALLOWED_AGENT_IDS=["system_analysis_agent"])

    assert settings.DYNAMIC_WORKFLOWS_ALLOWED_AGENT_IDS == ["system_analysis_agent"]
