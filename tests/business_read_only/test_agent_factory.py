"""Regression tests for business_read_only GoRules agent wiring."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _disable_langfuse(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ENABLE_LANGFUSE", "false")


_GORULES_CORE = {
    "gorules_search_rules",
    "gorules_list_files",
    "gorules_query_decision_table",
}


def test_gorules_agent_uses_supabase_gorules_tools() -> None:
    from business_read_only.agents.business_agent import business_read_only_agent

    tool_names = {getattr(t, "__name__", None) for t in business_read_only_agent.tools}
    assert _GORULES_CORE <= tool_names  # nosec
    assert not any(n and n.startswith("xano_kb_") for n in tool_names)  # nosec


def test_build_instruction_falls_back_when_gorules_docs_missing(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """Vendor docs are not bundled; the prompt should get a pointer instead."""
    from business_read_only.agents import agent_factory

    monkeypatch.setattr(
        agent_factory.settings, "GORULES_DOCS_FOLDER", str(tmp_path / "missing")
    )
    result = agent_factory._build_instruction("DOCS: {gorules_documentation}")  # noqa: SLF001
    assert "https://gorules.io/docs" in result  # nosec


def test_build_instruction_joins_local_gorules_docs(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """Locally provided GoRules docs are injected as plain markdown text."""
    from business_read_only.agents import agent_factory

    (tmp_path / "a.md").write_text("# Decision tables", encoding="utf-8")
    monkeypatch.setattr(agent_factory.settings, "GORULES_DOCS_FOLDER", str(tmp_path))
    result = agent_factory._build_instruction("DOCS: {gorules_documentation}")  # noqa: SLF001
    assert result == "DOCS: # Decision tables"  # nosec
