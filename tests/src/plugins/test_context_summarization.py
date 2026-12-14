"""Plugin budget maps must cover every agent the reservation is meant for.

The 128k output-reservation list was originally grepped from
``max_tokens=settings.ANTHROPIC_AGENT_LARGE_OUTPUT_MAX_TOKENS`` only, which
missed agents that hardcode ``max_tokens=128_000``.
"""

from __future__ import annotations

from src.config.agent_registry import get_domain_hints
from src.config.settings import settings
from src.plugins.context_summarization import (
    _LARGE_OUTPUT_AGENTS,
    _LIVE_MAX_CONTEXT_TOKENS_SETTINGS,
    _MAX_OUTPUT_TOKENS_SETTINGS,
    _SELF_MANAGED_CONTEXT_AGENTS,
)

# Agents that hardcode max_tokens=128_000 rather than the LARGE_OUTPUT setting.
_HARDCODED_128K_AGENTS = frozenset(
    {
        "bughunt_agent",
        "bughunt_issue_extractor",
        "web_quality_automation_engineer",
        "product_analyst_agent",
    }
)


def test_hardcoded_128k_plugin_agents_reserve_large_output() -> None:
    plugin_managed = _HARDCODED_128K_AGENTS - _SELF_MANAGED_CONTEXT_AGENTS
    assert plugin_managed <= _LARGE_OUTPUT_AGENTS
    for name in plugin_managed:
        assert _MAX_OUTPUT_TOKENS_SETTINGS[name] == (
            "ANTHROPIC_AGENT_LARGE_OUTPUT_MAX_TOKENS"
        )


def test_self_managed_128k_agents_are_excluded_from_plugin() -> None:
    assert "web_quality_automation_engineer" in _SELF_MANAGED_CONTEXT_AGENTS
    assert "product_analyst_agent" in _SELF_MANAGED_CONTEXT_AGENTS


def test_live_context_overrides_read_settings() -> None:
    assert (
        _LIVE_MAX_CONTEXT_TOKENS_SETTINGS["issue_to_pr_agent"]
        == "ISSUE_TO_PR_MAX_CONTEXT_TOKENS"
    )
    assert settings.ISSUE_TO_PR_MAX_CONTEXT_TOKENS != settings.MAX_CONTEXT_TOKENS
    for attr in _LIVE_MAX_CONTEXT_TOKENS_SETTINGS.values():
        value = getattr(settings, attr)
        assert isinstance(value, int)
        assert value > 0


def test_self_managed_agents_resolve_domain_hints() -> None:
    discovery_hints = get_domain_hints("discovery_agent")
    assert discovery_hints
    assert get_domain_hints("web_quality_automation_engineer") == discovery_hints
    assert get_domain_hints("product_analyst_agent")
