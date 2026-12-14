"""Verify GoRules tools are wired into business_read_only leaf agents."""

from __future__ import annotations

import pytest

# Required tool names per leaf agent.
_KB_TOOL_REQUIREMENTS: dict[str, set[str]] = {
    "gorules": {
        "gorules_search_rules",
        "gorules_list_files",
        "gorules_query_decision_table",
    },
    "buildship": {
        "buildship_search_workflows",
        "buildship_get_workflow",
        "get_statistics",
    },
}


def _tool_names(agent: object) -> set[str]:
    tools = getattr(agent, "tools", None)
    assert tools is not None, f"{agent!r} has no tools attribute"
    return {getattr(t, "__name__", getattr(t, "name", str(t))) for t in tools}


@pytest.fixture(autouse=True)
def _disable_langfuse(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ENABLE_LANGFUSE", "false")


@pytest.mark.parametrize(
    ("import_path", "attr", "kb_key", "forbidden_prefixes"),
    [
        (
            "business_read_only.agents.business_agent",
            "business_read_only_agent",
            "gorules",
            ("xano_kb_", "legacy_kb_"),
        ),
        (
            "api_builder_read_only.agents.buildship_agent",
            "api_builder_read_only_agent",
            "buildship",
            ("gorules_", "xano_kb_"),
        ),
    ],
)
def test_leaf_agent_has_expected_tools(
    import_path: str,
    attr: str,
    kb_key: str,
    forbidden_prefixes: tuple[str, ...],
) -> None:
    import importlib

    module = importlib.import_module(import_path)
    agent = getattr(module, attr)
    names = _tool_names(agent)
    required = _KB_TOOL_REQUIREMENTS[kb_key]

    missing = required - names
    assert not missing, f"{attr} missing tools: {sorted(missing)}"

    for prefix in forbidden_prefixes:
        leaked = sorted(n for n in names if n.startswith(prefix))
        assert not leaked, f"{attr} should not expose {prefix}* tools: {leaked}"


def test_business_rules_orchestrator_sub_agents_use_gorules() -> None:
    from business_read_only.agent import root_agent

    assert root_agent.name == "business_rules_orchestrator"  # nosec
    sub_names = {sa.name for sa in root_agent.sub_agents}
    assert sub_names == {
        "business_rules_readonly_agent",
    }  # nosec

    required = _KB_TOOL_REQUIREMENTS["gorules"]
    for sub in root_agent.sub_agents:
        names = _tool_names(sub)
        assert required <= names, f"{sub.name} missing {required - names}"  # nosec
        leaked = sorted(n for n in names if n.startswith(("xano_kb_", "legacy_kb_")))
        assert not leaked, f"{sub.name} still has Xano KB tools: {leaked}"  # nosec
