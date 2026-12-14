"""Tests for canonical topological scheduling of accepted workflow plans."""

from __future__ import annotations

from src.dynamic_workflows.compiler import compile_plan
from src.dynamic_workflows.models import WorkflowPlan, WorkflowTaskNode


def _node(
    node_id: str,
    *,
    agent_id: str = "system_analysis_agent",
    depends_on: list[str] | None = None,
) -> WorkflowTaskNode:
    return WorkflowTaskNode(
        node_id=node_id,
        agent_id=agent_id,
        task=f"Do {node_id}",
        depends_on=depends_on or [],
    )


def test_compiler_produces_canonical_waves_and_depth() -> None:
    plan = WorkflowPlan(
        schema_version="1.0",
        goal="Investigate",
        nodes=[
            _node("z_leaf", depends_on=["a", "m"]),
            _node("m", agent_id="orders_investigation_agent"),
            _node("a"),
        ],
    )

    schedule = compile_plan(plan)

    assert schedule.order == ["a", "m", "z_leaf"]
    assert schedule.waves == [["a", "m"], ["z_leaf"]]
    assert schedule.depth == 2


def test_parallel_nodes_are_ordered_stably_independent_of_input_order() -> None:
    first = WorkflowPlan(
        schema_version="1.0",
        goal="Investigate",
        nodes=[
            _node("bravo"),
            _node("alpha"),
            _node("charlie", depends_on=["alpha", "bravo"]),
        ],
    )
    second = WorkflowPlan(
        schema_version="1.0",
        goal="Investigate",
        nodes=[
            _node("charlie", depends_on=["bravo", "alpha"]),
            _node("alpha"),
            _node("bravo"),
        ],
    )

    assert compile_plan(first).waves == compile_plan(second).waves
    assert compile_plan(first).waves[0] == ["alpha", "bravo"]
