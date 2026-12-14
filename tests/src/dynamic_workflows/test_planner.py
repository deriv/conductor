"""Tests for structured planning with one bounded corrective attempt."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from src.config.agent_registry import AgentInfo
from src.dynamic_workflows.models import (
    PlannerCatalogEntry,
    PolicyIssue,
    WorkflowPlan,
    WorkflowTaskNode,
)
from src.dynamic_workflows.planner import PlanningError, plan_workflow
from src.dynamic_workflows.policy import PolicyLimits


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
        agent_id="orders_investigation_agent",
        display_name="Orders Investigator",
        description="Traces orders.",
        capabilities=("Trace orders",),
        routing_hint="When an order is mentioned.",
        keywords=("order",),
        auth_name="orders_investigation",
        read_only=True,
    ),
)

_LIMITS = PolicyLimits(
    max_nodes=3,
    max_depth=3,
    max_instruction_chars=200,
    max_dependency_input_chars=1_000,
    max_parallelism=2,
)

_VALID = WorkflowPlan(
    schema_version="1.0",
    goal="Investigate a latency spike.",
    nodes=[
        WorkflowTaskNode(
            node_id="scan",
            agent_id="system_analysis_agent",
            task="Inspect matching error logs.",
        )
    ],
)

_INVALID = WorkflowPlan(
    schema_version="1.0",
    goal="Investigate a latency spike.",
    nodes=[
        WorkflowTaskNode(
            node_id="scan",
            agent_id="missing_agent",
            task="Inspect matching error logs.",
        )
    ],
)


async def _plan_with(proposer) -> WorkflowPlan:
    return await plan_workflow(
        request="Why is checkout latency up?",
        catalog=[
            PlannerCatalogEntry(
                agent_id="system_analysis_agent",
                display_name="System Analyst",
                description="Investigates incidents.",
                capabilities=("Investigate",),
                routing_hint="When production is unhealthy.",
                keywords=("incident",),
                auth_name="system_analyst",
                read_only=True,
            )
        ],
        agents=_AGENTS,
        allowed_agents="all",
        workflow_allowlist=["system_analysis_agent", "orders_investigation_agent"],
        limits=_LIMITS,
        propose_plan=proposer,
        max_attempts=2,
    )


@pytest.mark.asyncio
async def test_accepts_schema_conformant_plan() -> None:
    async def proposer(request, catalog, feedback):
        assert request == "Why is checkout latency up?"
        assert [entry.agent_id for entry in catalog] == ["system_analysis_agent"]
        assert feedback is None
        return _VALID

    plan = await _plan_with(proposer)
    assert plan is _VALID


@pytest.mark.asyncio
async def test_malformed_output_is_not_executed() -> None:
    async def proposer(request, catalog, feedback):
        raise ValidationError.from_exception_data("WorkflowPlan", [])

    with pytest.raises(PlanningError, match="malformed"):
        await _plan_with(proposer)


@pytest.mark.asyncio
async def test_one_corrective_attempt_after_policy_rejection() -> None:
    calls: list[list[PolicyIssue] | None] = []

    async def proposer(request, catalog, feedback):
        calls.append(feedback)
        if feedback is None:
            return _INVALID
        assert any(issue.code == "unknown_agent" for issue in feedback)
        return _VALID

    plan = await _plan_with(proposer)
    assert plan is _VALID
    assert calls[0] is None
    assert calls[1] is not None


@pytest.mark.asyncio
async def test_second_rejection_is_terminal() -> None:
    async def proposer(request, catalog, feedback):
        return _INVALID

    with pytest.raises(PlanningError, match="rejected"):
        await _plan_with(proposer)
