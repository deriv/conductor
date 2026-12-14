"""Tests for specialist node adapters and isolated node inputs."""

from __future__ import annotations

import pytest

from src.config.agent_registry import AgentInfo
from src.dynamic_workflows.models import WorkflowTaskNode
from src.dynamic_workflows.nodes import (
    AgentLoadError,
    NodeAuthorizationError,
    build_node_input,
    load_specialist_agent,
)


def _agent(**overrides: object) -> AgentInfo:
    values: dict[str, object] = {
        "agent_id": "system_analysis_agent",
        "display_name": "System Analyst",
        "description": "Investigates incidents.",
        "capabilities": ("Investigate",),
        "routing_hint": "When production is unhealthy.",
        "keywords": ("incident",),
        "auth_name": "system_analyst",
        "read_only": True,
    }
    values.update(overrides)
    return AgentInfo(**values)  # type: ignore[arg-type]


_AGENTS = (
    _agent(),
    _agent(
        agent_id="business_rules_agent",
        display_name="Business Rules",
        description="Writes rules.",
        capabilities=("Write rules",),
        routing_hint="When a rule must change.",
        keywords=("rule",),
        auth_name="business_rules",
        read_only=False,
    ),
)

_MAPPINGS = {
    "system_analysis_agent": "system_analysis_agent.agent:root_agent",
}


def test_node_input_includes_only_declared_dependency_outputs() -> None:
    node = WorkflowTaskNode(
        node_id="correlate",
        agent_id="system_analysis_agent",
        task="Correlate logs with metrics.",
        depends_on=["scan"],
    )
    payload = build_node_input(
        request="Why is checkout latency up?",
        node=node,
        dependency_outputs={
            "scan": "12 matching errors",
            "other": "should not be included",
        },
    )

    assert payload["request"] == "Why is checkout latency up?"
    assert payload["task"] == "Correlate logs with metrics."
    assert payload["dependency_outputs"] == {"scan": "12 matching errors"}
    assert "other" not in payload["dependency_outputs"]


def test_load_specialist_uses_application_controlled_mapping() -> None:
    loaded = load_specialist_agent(
        "system_analysis_agent",
        agent_modules=_MAPPINGS,
        loader=lambda path: f"loaded:{path}",
        agents=_AGENTS,
        allowed_agents="all",
        workflow_allowlist=["system_analysis_agent"],
    )
    assert loaded == "loaded:system_analysis_agent.agent:root_agent"


def test_load_specialist_rejects_unmapped_and_unauthorized_agents() -> None:
    with pytest.raises(AgentLoadError):
        load_specialist_agent(
            "system_analysis_agent",
            agent_modules={},
            loader=lambda path: path,
            agents=_AGENTS,
            allowed_agents="all",
            workflow_allowlist=["system_analysis_agent"],
        )
    with pytest.raises(NodeAuthorizationError):
        load_specialist_agent(
            "system_analysis_agent",
            agent_modules=_MAPPINGS,
            loader=lambda path: path,
            agents=_AGENTS,
            allowed_agents=["orders_investigation"],
            workflow_allowlist=["system_analysis_agent"],
        )
    with pytest.raises(NodeAuthorizationError):
        load_specialist_agent(
            "business_rules_agent",
            agent_modules={"business_rules_agent": "business_rules.agent:root_agent"},
            loader=lambda path: path,
            agents=_AGENTS,
            allowed_agents="all",
            workflow_allowlist=["business_rules_agent"],
        )
