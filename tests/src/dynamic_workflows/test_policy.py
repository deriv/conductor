"""Tests for deterministic pre-execution workflow policy validation."""

from __future__ import annotations

from src.config.agent_registry import AgentInfo
from src.dynamic_workflows.models import WorkflowPlan, WorkflowTaskNode
from src.dynamic_workflows.policy import PolicyLimits, validate_plan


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

_LIMITS = PolicyLimits(
    max_nodes=4,
    max_depth=3,
    max_instruction_chars=80,
    max_dependency_input_chars=200,
    max_parallelism=2,
)


def _plan(*nodes: WorkflowTaskNode) -> WorkflowPlan:
    return WorkflowPlan(
        schema_version="1.0", goal="Investigate a spike.", nodes=list(nodes)
    )


def _node(
    node_id: str,
    agent_id: str = "system_analysis_agent",
    *,
    task: str = "Inspect logs.",
    depends_on: list[str] | None = None,
) -> WorkflowTaskNode:
    return WorkflowTaskNode(
        node_id=node_id,
        agent_id=agent_id,
        task=task,
        depends_on=depends_on or [],
    )


def _validate(plan: WorkflowPlan, *, allowed: list[str] | str = "all") -> list[str]:
    result = validate_plan(
        plan,
        agents=_AGENTS,
        allowed_agents=allowed,
        workflow_allowlist=[
            "system_analysis_agent",
            "orders_investigation_agent",
            "business_rules_agent",
        ],
        limits=_LIMITS,
    )
    return [issue.code for issue in result.issues]


def test_accepts_valid_bounded_dag() -> None:
    plan = _plan(
        _node("scan"),
        _node("correlate", depends_on=["scan"]),
    )
    result = validate_plan(
        plan,
        agents=_AGENTS,
        allowed_agents="all",
        workflow_allowlist=["system_analysis_agent", "orders_investigation_agent"],
        limits=_LIMITS,
    )
    assert result.accepted is True
    assert result.issues == []
    assert result.plan is plan


def test_rejects_duplicate_ids_unknown_deps_cycles_and_empty_graphs() -> None:
    duplicate = _plan(
        _node("scan"), _node("scan", agent_id="orders_investigation_agent")
    )
    unknown_dep = _plan(_node("scan", depends_on=["missing"]))
    cycle = _plan(
        _node("a", depends_on=["b"]),
        _node("b", depends_on=["a"]),
    )
    empty = _plan()
    disconnected = _plan(
        _node("scan"),
        _node("unrelated", agent_id="orders_investigation_agent", depends_on=["ghost"]),
    )

    assert "duplicate_node_id" in _validate(duplicate)
    assert "unknown_dependency" in _validate(unknown_dep)
    assert "cycle" in _validate(cycle)
    assert "empty_plan" in _validate(empty)
    assert "unknown_dependency" in _validate(disconnected)


def test_rejects_unknown_unauthorized_and_write_capable_agents() -> None:
    unknown = _plan(_node("scan", "missing_agent"))
    unauthorized = _plan(_node("scan"))
    write = _plan(_node("change", "business_rules_agent"))

    assert "unknown_agent" in _validate(unknown)
    assert "unauthorized_agent" in _validate(
        unauthorized, allowed=["orders_investigation"]
    )
    assert "write_capable_agent" in _validate(write)


def test_rejects_every_configured_resource_limit() -> None:
    too_many_nodes = _plan(
        _node("a"),
        _node("b", depends_on=["a"]),
        _node("c", depends_on=["b"]),
        _node("d", depends_on=["c"]),
        _node("e", depends_on=["d"]),
    )
    too_deep = _plan(
        _node("a"),
        _node("b", depends_on=["a"]),
        _node("c", depends_on=["b"]),
        _node("d", depends_on=["c"]),
    )
    long_task = _plan(_node("scan", task="x" * 81))
    wide_wave = _plan(
        _node("a"),
        _node("b", agent_id="orders_investigation_agent"),
        _node("c"),
    )

    assert "max_nodes" in _validate(too_many_nodes)
    assert "max_depth" in _validate(too_deep)
    assert "max_instruction_chars" in _validate(long_task)
    assert "max_parallelism" in _validate(wide_wave)
