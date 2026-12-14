"""Tests for the metadata-only agent capability search fallback."""

from __future__ import annotations

import pytest

from slack_orchestrator.callbacks.authorization_callback import (
    clear_authorization_context,
    set_authorization_context,
)
from src.config.agent_registry import AgentInfo
from src.config.settings import settings
from src.tools.agent_capability_search import (
    _NO_MATCH_INSTRUCTION,
    match_agent_capabilities,
    search_agent_capabilities,
)
from src.tools.authz import AgentAuthorizationError


def _agent(**overrides: object) -> AgentInfo:
    values: dict[str, object] = {
        "agent_id": "sample_agent",
        "display_name": "Sample Agent",
        "description": "Does sample work.",
        "capabilities": ("Do sample work",),
        "routing_hint": "When the user needs sample work.",
        "keywords": ("sample",),
        "auth_name": "sample",
    }
    values.update(overrides)
    return AgentInfo(**values)  # type: ignore[arg-type]


_CATALOG = (
    _agent(
        agent_id="playwright_agent",
        display_name="Playwright Tester",
        description="Runs Playwright end-to-end tests.",
        capabilities=("Generate or run Playwright end-to-end test suites",),
        routing_hint="When the user needs Playwright tests.",
        keywords=("playwright", "e2e test"),
        auth_name="playwright",
    ),
    _agent(
        agent_id="order_agent",
        display_name="Orders Investigator",
        description="Traces order status.",
        capabilities=("Trace order status",),
        routing_hint="When the user asks about an order or its status.",
        keywords=("order", "status"),
        auth_name="orders_investigation",
        read_only=True,
    ),
    _agent(
        agent_id="hidden_internal",
        display_name="Hidden Internal",
        description="Runs Playwright secretly.",
        capabilities=("Playwright internals",),
        routing_hint="Internal Playwright specialist.",
        keywords=("playwright",),
        auth_name="hidden",
        internal=True,
    ),
)


def test_playwright_query_ranks_matching_agent_first() -> None:
    result = match_agent_capabilities(
        "run playwright tests",
        agents=_CATALOG,
    )
    assert result["match_count"] >= 1
    assert result["matches"][0]["agent_id"] == "playwright_agent"
    assert "routing hints only" in result["instruction"]
    assert result["matches"][0]["read_only"] is False


def test_partial_keyword_match_finds_order_agent() -> None:
    result = match_agent_capabilities("order status", agents=_CATALOG)
    ids = [row["agent_id"] for row in result["matches"]]
    assert ids[0] == "order_agent"
    assert result["matches"][0]["read_only"] is True


def test_no_match_hands_back_without_inventing_target() -> None:
    result = match_agent_capabilities("zzzznotarealcapability", agents=_CATALOG)
    assert result["matches"] == []
    assert result["match_count"] == 0
    assert result["instruction"] == _NO_MATCH_INSTRUCTION


def test_internal_agents_are_excluded() -> None:
    result = match_agent_capabilities("playwright", agents=_CATALOG)
    ids = [row["agent_id"] for row in result["matches"]]
    assert "playwright_agent" in ids
    assert "hidden_internal" not in ids


def test_allowed_agents_filter_hides_unauthorized_matches() -> None:
    result = match_agent_capabilities(
        "playwright",
        agents=_CATALOG,
        allowed_agents=["orders_investigation"],
    )
    assert result["matches"] == []
    assert result["instruction"] == _NO_MATCH_INSTRUCTION


def test_max_results_is_capped() -> None:
    extra = _CATALOG + (
        _agent(
            agent_id="playwright_helper",
            display_name="Playwright Helper",
            description="Helps with Playwright flakes.",
            capabilities=("Heal Playwright tests",),
            routing_hint="When Playwright tests flake.",
            keywords=("playwright",),
            auth_name="playwright_helper",
        ),
    )
    result = match_agent_capabilities("playwright", max_results=1, agents=extra)
    assert result["match_count"] == 1
    oversized = match_agent_capabilities("playwright", max_results=99, agents=extra)
    assert (
        oversized["match_count"]
        <= settings.AGENT_CAPABILITY_SEARCH_HARD_CAP_MAX_RESULTS
    )


def test_empty_and_oversized_queries_are_rejected() -> None:
    empty = match_agent_capabilities("   ", agents=_CATALOG)
    assert empty["error"] == "query must be a non-empty string"
    assert empty["matches"] == []
    too_long = match_agent_capabilities(
        "x" * (settings.AGENT_CAPABILITY_SEARCH_MAX_QUERY_CHARS + 1),
        agents=_CATALOG,
    )
    assert "exceeds" in too_long["error"]
    assert too_long["matches"] == []


def test_live_registry_playwright_prefers_discovery() -> None:
    result = match_agent_capabilities("playwright e2e test")
    assert result["matches"]
    assert result["matches"][0]["agent_id"] == "discovery_agent"


class TestSearchToolAuthorization:
    def setup_method(self) -> None:
        clear_authorization_context()

    def teardown_method(self) -> None:
        clear_authorization_context()

    def test_write_user_with_all_agents_sees_discovery(self) -> None:
        set_authorization_context(
            allowed_agents="all",
            user_email="admin@example.com",
            access_level="write",
            session_id="cap-search-write",
        )
        result = search_agent_capabilities("playwright")
        assert result["matches"][0]["agent_id"] == "discovery_agent"

    def test_read_user_does_not_see_unauthorized_write_agents(self) -> None:
        set_authorization_context(
            allowed_agents=["business_read_only"],
            user_email="readonly@example.com",
            access_level="read",
            session_id="cap-search-read",
        )
        result = search_agent_capabilities("playwright")
        ids = [row["agent_id"] for row in result["matches"]]
        assert "discovery_agent" not in ids

    def test_access_request_user_cannot_enumerate(self) -> None:
        set_authorization_context(
            allowed_agents=["business_read_only"],
            user_email="pending@example.com",
            access_level="access_request",
            session_id="cap-search-access-request",
        )
        with pytest.raises(AgentAuthorizationError):
            search_agent_capabilities("playwright")
