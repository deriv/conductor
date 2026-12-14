"""Tests for dependency-aware workflow execution and failure isolation."""

from __future__ import annotations

import asyncio

import pytest

from src.config.agent_registry import AgentInfo
from src.dynamic_workflows.executor import (
    MissingAcceptedPlanError,
    WorkflowProgress,
    execute_plan,
)
from src.dynamic_workflows.models import (
    NodeStatus,
    WorkflowPlan,
    WorkflowTaskNode,
)
from src.dynamic_workflows.policy import PolicyLimits
from src.logging.request_context import bind_log_context, clear_log_context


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
    max_nodes=4,
    max_depth=3,
    max_instruction_chars=200,
    max_dependency_input_chars=1_000,
    max_parallelism=2,
    max_runtime_seconds=1,
)


def _node(
    node_id: str,
    agent_id: str = "system_analysis_agent",
    *,
    depends_on: list[str] | None = None,
) -> WorkflowTaskNode:
    return WorkflowTaskNode(
        node_id=node_id,
        agent_id=agent_id,
        task=f"Do {node_id}",
        depends_on=depends_on or [],
    )


@pytest.mark.asyncio
async def test_sequential_nodes_wait_for_dependencies_and_isolate_inputs() -> None:
    plan = WorkflowPlan(
        schema_version="1.0",
        goal="Investigate",
        nodes=[_node("scan"), _node("correlate", depends_on=["scan"])],
    )
    seen: list[tuple[str, dict[str, object]]] = []

    async def run_node(node, payload):
        seen.append((node.node_id, payload))
        return f"out:{node.node_id}"

    result = await execute_plan(
        plan=plan,
        request="Why is checkout latency up?",
        agents=_AGENTS,
        allowed_agents="all",
        workflow_allowlist=["system_analysis_agent"],
        agent_modules={
            "system_analysis_agent": "system_analysis_agent.agent:root_agent"
        },
        limits=_LIMITS,
        run_node=run_node,
        workflow_id="wf-seq",
    )

    assert [node.node_id for node in result.node_results] == ["scan", "correlate"]
    assert all(item.status is NodeStatus.SUCCEEDED for item in result.node_results)
    assert seen[0][1]["dependency_outputs"] == {}
    assert seen[1][1]["dependency_outputs"] == {"scan": "out:scan"}
    assert "correlate" not in seen[0][1]["dependency_outputs"]


@pytest.mark.asyncio
async def test_executor_emits_node_lifecycle_events(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.dynamic_workflows import executor as executor_mod

    events: list[dict[str, object]] = []

    def capture_node(**kwargs):
        events.append(kwargs)

    monkeypatch.setattr(executor_mod, "emit_node_event", capture_node)

    async def run_node(node, payload):
        return f"out:{node.node_id}"

    await execute_plan(
        plan=WorkflowPlan(
            schema_version="1.0",
            goal="Investigate",
            nodes=[_node("scan")],
        ),
        request="Investigate.",
        agents=_AGENTS,
        allowed_agents="all",
        workflow_allowlist=["system_analysis_agent"],
        agent_modules={
            "system_analysis_agent": "system_analysis_agent.agent:root_agent"
        },
        limits=_LIMITS,
        run_node=run_node,
        workflow_id="wf-tel",
    )
    statuses = [item["result"].status for item in events]
    assert NodeStatus.RUNNING in statuses
    assert NodeStatus.SUCCEEDED in statuses
    assert all(item["workflow_id"] == "wf-tel" for item in events)
    assert all("output" not in item for item in events)


@pytest.mark.asyncio
async def test_independent_nodes_run_with_bounded_parallelism() -> None:
    plan = WorkflowPlan(
        schema_version="1.0",
        goal="Investigate",
        nodes=[
            _node("alpha"),
            _node("bravo", agent_id="orders_investigation_agent"),
        ],
    )
    current = 0
    max_current = 0
    order: list[str] = []

    async def run_node(node, payload):
        nonlocal current, max_current
        current += 1
        max_current = max(max_current, current)
        order.append(node.node_id)
        await asyncio.sleep(0.05)
        current -= 1
        return f"out:{node.node_id}"

    result = await execute_plan(
        plan=plan,
        request="Compare logs and orders.",
        agents=_AGENTS,
        allowed_agents="all",
        workflow_allowlist=["system_analysis_agent", "orders_investigation_agent"],
        agent_modules={
            "system_analysis_agent": "system_analysis_agent.agent:root_agent",
            "orders_investigation_agent": "orders_investigation_agent.agent:root_agent",
        },
        limits=_LIMITS,
        run_node=run_node,
        workflow_id="wf-par",
    )

    assert order == ["alpha", "bravo"]
    assert max_current == 2
    assert {item.node_id for item in result.node_results} == {"alpha", "bravo"}


@pytest.mark.asyncio
async def test_failed_branch_blocks_dependents_and_continues_independent_work() -> None:
    plan = WorkflowPlan(
        schema_version="1.0",
        goal="Investigate",
        nodes=[
            _node("failing"),
            _node("ok", agent_id="orders_investigation_agent"),
            _node("blocked", depends_on=["failing"]),
        ],
    )

    async def run_node(node, payload):
        if node.node_id == "failing":
            raise RuntimeError("boom")
        return f"out:{node.node_id}"

    result = await execute_plan(
        plan=plan,
        request="Investigate both branches.",
        agents=_AGENTS,
        allowed_agents="all",
        workflow_allowlist=["system_analysis_agent", "orders_investigation_agent"],
        agent_modules={
            "system_analysis_agent": "system_analysis_agent.agent:root_agent",
            "orders_investigation_agent": "orders_investigation_agent.agent:root_agent",
        },
        limits=_LIMITS,
        run_node=run_node,
        workflow_id="wf-fail",
        synthesize=lambda **kwargs: pytest.fail("synthesis should not run"),
    )

    by_id = {item.node_id: item for item in result.node_results}
    assert by_id["failing"].status is NodeStatus.FAILED
    assert by_id["failing"].error_category == "node_failed"
    assert by_id["ok"].status is NodeStatus.SUCCEEDED
    assert by_id["blocked"].status is NodeStatus.BLOCKED
    assert result.status == "partial"
    assert result.synthesis is None


@pytest.mark.asyncio
async def test_node_failure_logs_sanitized_trace_fields(
    caplog: pytest.LogCaptureFixture,
) -> None:
    plan = WorkflowPlan(
        schema_version="1.0",
        goal="Investigate",
        nodes=[_node("only")],
    )

    async def run_node(node, payload):
        raise RuntimeError("boom secret=supersecret token=abc123")

    bind_log_context(
        session_id="1234567890.123456",
        channel_id="C01234567",
        slack_user_id="U01234567",
        app_name="slack_orchestrator",
        entrypoint="dynamic_workflow",
        run_id="wf-log",
    )
    try:
        with caplog.at_level("ERROR"):
            await execute_plan(
                plan=plan,
                request="Investigate.",
                agents=_AGENTS,
                allowed_agents="all",
                workflow_allowlist=["system_analysis_agent"],
                agent_modules={
                    "system_analysis_agent": "system_analysis_agent.agent:root_agent"
                },
                limits=_LIMITS,
                run_node=run_node,
                workflow_id="wf-log",
            )
    finally:
        clear_log_context()

    blob = caplog.text
    assert "dynamic_workflow_node_failed" in blob
    assert "wf-log" in blob
    assert '"node_id": "only"' in blob
    assert "system_analysis_agent" in blob
    assert "RuntimeError" in blob
    assert "1234567890.123456" in blob
    assert "C01234567" in blob
    assert "U01234567" in blob
    assert "supersecret" not in blob
    assert "abc123" not in blob
    assert "secret=[REDACTED]" in blob
    assert "token=[REDACTED]" in blob


@pytest.mark.asyncio
async def test_no_success_bypasses_synthesis() -> None:
    plan = WorkflowPlan(
        schema_version="1.0",
        goal="Investigate",
        nodes=[_node("only")],
    )

    async def run_node(node, payload):
        raise RuntimeError("boom")

    result = await execute_plan(
        plan=plan,
        request="Investigate.",
        agents=_AGENTS,
        allowed_agents="all",
        workflow_allowlist=["system_analysis_agent"],
        agent_modules={
            "system_analysis_agent": "system_analysis_agent.agent:root_agent"
        },
        limits=_LIMITS,
        run_node=run_node,
        workflow_id="wf-none",
        synthesize=lambda **kwargs: pytest.fail("synthesis should not run"),
    )

    assert result.status == "failed"
    assert result.synthesis is None
    assert result.node_results[0].status is NodeStatus.FAILED


@pytest.mark.asyncio
async def test_runtime_limit_stops_remaining_work() -> None:
    plan = WorkflowPlan(
        schema_version="1.0",
        goal="Investigate",
        nodes=[_node("slow"), _node("later", depends_on=["slow"])],
    )
    started = {"t": 0.0}

    def clock() -> float:
        return started["t"]

    async def run_node(node, payload):
        started["t"] = 1.0
        return f"out:{node.node_id}"

    limits = PolicyLimits(
        max_nodes=4,
        max_depth=3,
        max_instruction_chars=200,
        max_dependency_input_chars=1_000,
        max_parallelism=2,
        max_runtime_seconds=0.01,
    )
    result = await execute_plan(
        plan=plan,
        request="Investigate.",
        agents=_AGENTS,
        allowed_agents="all",
        workflow_allowlist=["system_analysis_agent"],
        agent_modules={
            "system_analysis_agent": "system_analysis_agent.agent:root_agent"
        },
        limits=limits,
        run_node=run_node,
        workflow_id="wf-time",
        clock=clock,
    )
    by_id = {item.node_id: item for item in result.node_results}
    assert by_id["later"].status in {NodeStatus.BLOCKED, NodeStatus.FAILED}
    assert any(item.error_category == "policy_limit" for item in result.node_results)


@pytest.mark.asyncio
async def test_executor_emits_progress_on_node_start_and_end() -> None:
    plan = WorkflowPlan(
        schema_version="1.0",
        goal="Investigate",
        nodes=[_node("scan"), _node("correlate", depends_on=["scan"])],
    )
    snapshots: list[list[tuple[str, NodeStatus]]] = []

    async def on_progress(progress: WorkflowProgress) -> None:
        snapshots.append([(item.node_id, item.status) for item in progress.node_states])

    async def run_node(node, payload):
        return f"out:{node.node_id}"

    await execute_plan(
        plan=plan,
        request="Why is checkout latency up?",
        agents=_AGENTS,
        allowed_agents="all",
        workflow_allowlist=["system_analysis_agent"],
        agent_modules={
            "system_analysis_agent": "system_analysis_agent.agent:root_agent"
        },
        limits=_LIMITS,
        run_node=run_node,
        workflow_id="wf-progress",
        on_progress=on_progress,
    )

    assert snapshots[0] == [
        ("scan", NodeStatus.RUNNING),
        ("correlate", NodeStatus.PENDING),
    ]
    assert ("scan", NodeStatus.SUCCEEDED) in snapshots[1]
    assert snapshots[-1] == [
        ("scan", NodeStatus.SUCCEEDED),
        ("correlate", NodeStatus.SUCCEEDED),
    ]


@pytest.mark.asyncio
async def test_resume_without_accepted_plan_fails_safely() -> None:
    with pytest.raises(MissingAcceptedPlanError):
        await execute_plan(
            plan=None,
            request="Investigate.",
            agents=_AGENTS,
            allowed_agents="all",
            workflow_allowlist=["system_analysis_agent"],
            agent_modules={
                "system_analysis_agent": "system_analysis_agent.agent:root_agent"
            },
            limits=_LIMITS,
            run_node=lambda node, payload: None,
            workflow_id="wf-resume",
        )
