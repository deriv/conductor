"""Specialists whose services are not configured are hidden from routing."""

from __future__ import annotations

import pytest

from src.config import agent_availability, agent_registry
from src.config.settings import settings
from src.utils import github_app_auth

_BLANK = {
    "CORE_AUTOMATION_SUPABASE_URL": "",
    "CORE_AUTOMATION_SUPABASE_API_KEY": "",
    "GITHUB_ORG": "",
    "API_BUILDER_GITHUB_REPOSITORY": "",
    "BUSINESS_RULES_DB_BACKEND": "supabase",
    "BUILDSHIP_DB_BACKEND": "supabase",
    "CORE_DATADOG_API_KEY": None,
    "CORE_DATADOG_APPLICATION_KEY": None,
    "INCIDENT_IO_API_KEY": None,
    "BIGQUERY_PROJECT_ID": "",
    "POSTHOG_API_KEY": "",
}


@pytest.fixture
def bare(monkeypatch: pytest.MonkeyPatch):
    """Nothing but a model configured; returns a setter for individual settings."""
    for name, value in _BLANK.items():
        monkeypatch.setattr(settings, name, value)
    monkeypatch.setattr(github_app_auth, "is_app_configured", lambda: False)

    def _set(**values) -> None:
        for name, value in values.items():
            monkeypatch.setattr(settings, name, value)

    return _set


def test_bare_install_keeps_only_self_contained_specialists(bare) -> None:
    routable = {a.agent_id for a in agent_registry.get_routable_agents()}
    assert routable == {"discovery_agent", "spec_agent"}  # nosec


def test_github_app_unlocks_github_specialists(bare, monkeypatch) -> None:
    monkeypatch.setattr(github_app_auth, "is_app_configured", lambda: True)
    routable = {a.agent_id for a in agent_registry.get_routable_agents()}
    assert {"code_review_agent", "issue_to_pr_agent", "spec_coder_agent"} <= routable  # nosec
    # Still need their repository settings.
    assert "business_rules_agent" not in routable  # nosec
    assert "api_builder_agent" not in routable  # nosec


def test_supabase_unlocks_knowledge_base_specialists(bare) -> None:
    bare(
        CORE_AUTOMATION_SUPABASE_URL="https://x.supabase.co",
        CORE_AUTOMATION_SUPABASE_API_KEY="key",
    )
    for agent_id in (
        "api_agent",
        "business_rules_readonly_agent",
        "api_builder_readonly_agent",
    ):
        assert agent_availability.is_agent_available(agent_id), agent_id  # nosec


def test_any_one_observability_source_unlocks_system_analysis(bare) -> None:
    assert not agent_availability.is_agent_available("system_analysis_agent")  # nosec
    bare(POSTHOG_API_KEY="phx_key")
    assert agent_availability.is_agent_available("system_analysis_agent")  # nosec


def test_half_configured_datadog_does_not_count(bare) -> None:
    bare(CORE_DATADOG_API_KEY="api-only")
    assert not agent_availability.is_agent_available("system_analysis_agent")  # nosec


def test_adk_runtime_name_resolves_to_registry_entry(bare) -> None:
    assert agent_availability.is_agent_available("web_quality_automation_engineer")  # nosec


def test_unavailable_section_names_agent_and_requirement(bare) -> None:
    section = agent_registry.build_unavailable_agents_section()

    assert section.startswith("### ")  # nosec
    assert "`code_review_agent`" in section  # nosec
    assert "GitHub App" in section  # nosec
    assert "`spec_agent`" not in section  # nosec


def test_unavailable_section_empty_when_everything_configured(monkeypatch) -> None:
    monkeypatch.setattr(agent_availability, "missing_requirement", lambda _id: None)
    assert agent_registry.build_unavailable_agents_section() == ""  # nosec


def test_rosters_and_tiles_exclude_unavailable_agents(bare) -> None:
    team = agent_registry.build_orchestrator_team_section()
    classify = agent_registry.build_classify_roster()
    tiles = str(agent_registry.build_app_home_agent_blocks())

    for text in (team, classify):
        assert "`spec_agent`" in text  # nosec
        assert "`code_review_agent`" not in text  # nosec
    code_reviewer = agent_registry.get_agent("code_review_agent")
    assert code_reviewer is not None  # nosec
    assert code_reviewer.display_name not in tiles  # nosec
