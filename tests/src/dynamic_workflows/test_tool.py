"""Tests for the opt-in Slack dynamic workflow tool."""

from __future__ import annotations

import pytest

from src.config.settings import Settings
from src.dynamic_workflows.models import (
    NodeResult,
    NodeStatus,
    WorkflowPlan,
    WorkflowResult,
    WorkflowTaskNode,
)
from src.dynamic_workflows.planner import PlanningError
from src.dynamic_workflows.tool import clear_pending_workflows, run_dynamic_workflow


@pytest.fixture(autouse=True)
def _reset_pending_workflows() -> None:
    clear_pending_workflows()
    yield
    clear_pending_workflows()


def _settings(**overrides) -> Settings:
    return Settings(_env_file=None, **overrides)  # type: ignore[call-arg]


def _plan() -> WorkflowPlan:
    return WorkflowPlan(
        schema_version="1.0",
        goal="Investigate",
        nodes=[
            WorkflowTaskNode(
                node_id="scan",
                agent_id="system_analysis_agent",
                task="Inspect logs.",
            )
        ],
    )


@pytest.mark.asyncio
async def test_feature_disabled_refuses_without_planning() -> None:
    called = {"plan": False}

    async def planner(**kwargs):
        called["plan"] = True
        raise AssertionError("planner should not run")

    result = await run_dynamic_workflow(
        request="Investigate checkout latency.",
        settings=_settings(DYNAMIC_WORKFLOWS_ENABLED=False),
        allowed_agents="all",
        planner=planner,
        executor=lambda **kwargs: None,
    )
    assert result["ok"] is False
    assert result["error"] == "feature_disabled"
    assert called["plan"] is False


@pytest.mark.asyncio
async def test_missing_allowed_agents_fails_closed() -> None:
    called = {"plan": False}

    async def planner(**kwargs):
        called["plan"] = True
        raise AssertionError("planner should not run")

    result = await run_dynamic_workflow(
        request="Investigate checkout latency.",
        settings=_settings(
            DYNAMIC_WORKFLOWS_ENABLED=True,
            DYNAMIC_WORKFLOWS_ALLOWED_AGENT_IDS=["system_analysis_agent"],
        ),
        allowed_agents=None,
        planner=planner,
        executor=lambda **kwargs: None,
    )
    assert result["ok"] is False
    assert result["error"] == "unauthorized"
    assert called["plan"] is False


@pytest.mark.asyncio
async def test_planning_failure_is_returned_safely() -> None:
    async def planner(**kwargs):
        raise PlanningError("rejected")

    result = await run_dynamic_workflow(
        request="Investigate checkout latency.",
        settings=_settings(
            DYNAMIC_WORKFLOWS_ENABLED=True,
            DYNAMIC_WORKFLOWS_ALLOWED_AGENT_IDS=["system_analysis_agent"],
        ),
        allowed_agents="all",
        planner=planner,
        executor=lambda **kwargs: None,
    )
    assert result["ok"] is False
    assert result["error"] == "planning_failed"


@pytest.mark.asyncio
async def test_accepted_plan_executes_and_returns_partial_results() -> None:
    captured: dict[str, object] = {}

    async def planner(**kwargs):
        captured["allowed_agents"] = kwargs["allowed_agents"]
        captured["request"] = kwargs["request"]
        return _plan()

    async def executor(**kwargs):
        captured["plan"] = kwargs["plan"]
        return WorkflowResult(
            workflow_id="wf-1",
            status="partial",
            node_results=[
                NodeResult(
                    node_id="scan",
                    agent_id="system_analysis_agent",
                    status=NodeStatus.SUCCEEDED,
                    output="Found 12 matching errors.",
                )
            ],
            synthesis="Found 12 matching errors.\nMissing or failed work remains.",
        )

    planned = await run_dynamic_workflow(
        request="Investigate checkout latency.",
        settings=_settings(
            DYNAMIC_WORKFLOWS_ENABLED=True,
            DYNAMIC_WORKFLOWS_ALLOWED_AGENT_IDS=["system_analysis_agent"],
        ),
        allowed_agents=["system_analyst"],
        planner=planner,
        executor=executor,
    )
    assert planned["ok"] is True
    assert planned["status"] == "awaiting_confirmation"
    assert "scan" in planned["graph"]
    assert captured.get("plan") is None

    result = await run_dynamic_workflow(
        request="Investigate checkout latency.",
        workflow_id=planned["workflow_id"],
        confirmed=True,
        settings=_settings(
            DYNAMIC_WORKFLOWS_ENABLED=True,
            DYNAMIC_WORKFLOWS_ALLOWED_AGENT_IDS=["system_analysis_agent"],
        ),
        allowed_agents=["system_analyst"],
        planner=planner,
        executor=executor,
    )
    assert result["ok"] is True
    assert result["status"] == "partial"
    assert "Found 12 matching errors." in result["synthesis"]
    assert captured["allowed_agents"] == ["system_analyst"]
    assert captured["request"] == "Investigate checkout latency."


@pytest.mark.asyncio
async def test_tool_logs_workflow_lifecycle_events(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.dynamic_workflows import tool as tool_mod

    logged: list[tuple[str, dict[str, object]]] = []

    def capture(*, sink=None, **kwargs):
        logged.append(kwargs)
        if sink is not None:
            sink(kwargs)

    monkeypatch.setattr(tool_mod, "emit_workflow_event", capture)

    async def planner(**kwargs):
        return _plan()

    async def executor(**kwargs):
        return WorkflowResult(
            workflow_id=kwargs["workflow_id"],
            status="succeeded",
            synthesis="ok",
        )

    settings = _settings(
        DYNAMIC_WORKFLOWS_ENABLED=True,
        DYNAMIC_WORKFLOWS_ALLOWED_AGENT_IDS=["system_analysis_agent"],
    )
    planned = await run_dynamic_workflow(
        request="Investigate checkout latency.",
        settings=settings,
        allowed_agents="all",
        planner=planner,
        executor=executor,
    )
    await run_dynamic_workflow(
        request="Investigate checkout latency.",
        workflow_id=planned["workflow_id"],
        confirmed=True,
        settings=settings,
        allowed_agents="all",
        planner=planner,
        executor=executor,
    )
    statuses = [item["status"] for item in logged]
    assert "awaiting_confirmation" in statuses
    assert "succeeded" in statuses


@pytest.mark.asyncio
async def test_default_path_uses_planner_and_specialist_runner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.dynamic_workflows import tool as tool_mod

    propose_calls: list[object] = []
    run_calls: list[dict[str, object]] = []

    async def fake_propose(request, catalog, feedback):
        propose_calls.append((request, [entry.agent_id for entry in catalog], feedback))
        return _plan()

    async def fake_run_node(node, payload):
        run_calls.append({"node_id": node.node_id, "payload": payload})
        return "Found 12 matching errors."

    monkeypatch.setattr(tool_mod, "_propose_plan_with_agent", fake_propose)
    monkeypatch.setattr(tool_mod, "_run_specialist_node", fake_run_node)

    settings = _settings(
        DYNAMIC_WORKFLOWS_ENABLED=True,
        DYNAMIC_WORKFLOWS_ALLOWED_AGENT_IDS=["system_analysis_agent"],
        DYNAMIC_WORKFLOWS_MAX_PLANNING_ATTEMPTS=2,
        DYNAMIC_WORKFLOWS_AGENT_MODULES={
            "system_analysis_agent": "system_analysis_agent.agent:root_agent"
        },
    )
    planned = await run_dynamic_workflow(
        request="Smoke-test checkout latency.",
        settings=settings,
        allowed_agents="all",
    )
    assert propose_calls, "default path must invoke the planner"
    assert not run_calls, "specialists must wait for confirmation"
    assert planned["status"] == "awaiting_confirmation"

    result = await run_dynamic_workflow(
        request="Smoke-test checkout latency.",
        workflow_id=planned["workflow_id"],
        confirmed=True,
        settings=settings,
        allowed_agents="all",
    )
    assert run_calls, "default path must invoke specialists after confirmation"
    assert result["ok"] is True
    assert result["error"] != "planning_failed" if "error" in result else True
    assert "Found 12 matching errors." in result["synthesis"]


@pytest.mark.asyncio
async def test_confirmed_execution_attaches_progress_reporter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.dynamic_workflows import tool as tool_mod

    captured: dict[str, object] = {}
    sentinel = object()

    async def fake_execute_plan(**kwargs):
        captured["on_progress"] = kwargs.get("on_progress")
        return WorkflowResult(
            workflow_id=kwargs["workflow_id"],
            status="succeeded",
            node_results=[
                NodeResult(
                    node_id="scan",
                    agent_id="system_analysis_agent",
                    status=NodeStatus.SUCCEEDED,
                    output="ok",
                )
            ],
            synthesis="ok",
        )

    monkeypatch.setattr(tool_mod, "execute_plan", fake_execute_plan)
    monkeypatch.setattr(
        tool_mod,
        "_slack_progress_reporter",
        lambda settings: sentinel,
    )

    async def planner(**kwargs):
        return _plan()

    planned = await run_dynamic_workflow(
        request="Investigate checkout latency.",
        settings=_settings(
            DYNAMIC_WORKFLOWS_ENABLED=True,
            DYNAMIC_WORKFLOWS_ALLOWED_AGENT_IDS=["system_analysis_agent"],
        ),
        allowed_agents="all",
        planner=planner,
    )
    await run_dynamic_workflow(
        request="Investigate checkout latency.",
        workflow_id=planned["workflow_id"],
        confirmed=True,
        settings=_settings(
            DYNAMIC_WORKFLOWS_ENABLED=True,
            DYNAMIC_WORKFLOWS_ALLOWED_AGENT_IDS=["system_analysis_agent"],
        ),
        allowed_agents="all",
    )
    assert captured["on_progress"] is sentinel


@pytest.mark.asyncio
async def test_confirmation_rejects_unknown_or_unconfirmed_workflow() -> None:
    executed = {"count": 0}

    async def planner(**kwargs):
        return _plan()

    async def executor(**kwargs):
        executed["count"] += 1
        return WorkflowResult(workflow_id=kwargs["workflow_id"], status="succeeded")

    settings = _settings(
        DYNAMIC_WORKFLOWS_ENABLED=True,
        DYNAMIC_WORKFLOWS_ALLOWED_AGENT_IDS=["system_analysis_agent"],
    )
    missing = await run_dynamic_workflow(
        request="Investigate checkout latency.",
        workflow_id="wf-missing",
        confirmed=True,
        settings=settings,
        allowed_agents="all",
        planner=planner,
        executor=executor,
    )
    assert missing["ok"] is False
    assert missing["error"] == "confirmation_required"
    assert executed["count"] == 0
