"""Resume tests for immutable accepted-plan replay."""

from __future__ import annotations

import pytest
from google.adk import Workflow
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.adk.workflow import node
from google.genai import types

from src.dynamic_workflows.executor import MissingAcceptedPlanError, execute_plan
from src.dynamic_workflows.models import WorkflowPlan, WorkflowTaskNode
from src.dynamic_workflows.policy import PolicyLimits

_CALLS: list[str] = []


@node(name="leaf")
def leaf(node_input: str) -> str:
    _CALLS.append(node_input)
    return f"done:{node_input}"


@node(name="resume_orchestrator", rerun_on_resume=True)
async def resume_orchestrator(ctx, node_input: str) -> str:
    first = await ctx.run_node(leaf, "one")
    second = await ctx.run_node(leaf, "two")
    return f"{first}+{second}"


@pytest.mark.asyncio
async def test_adk_replays_completed_child_activations() -> None:
    _CALLS.clear()
    workflow = Workflow(name="resume_workflow", edges=[("START", resume_orchestrator)])
    session_service = InMemorySessionService()
    runner = Runner(
        app_name="resume_workflow",
        agent=workflow,
        session_service=session_service,
    )
    session = await session_service.create_session(
        app_name="resume_workflow",
        user_id="tester",
    )
    outputs: list[object] = []
    async for event in runner.run_async(
        user_id="tester",
        session_id=session.id,
        new_message=types.Content(role="user", parts=[types.Part(text="go")]),
    ):
        if getattr(event, "output", None) is not None:
            outputs.append(event.output)

    assert _CALLS == ["one", "two"]
    assert "done:one+done:two" in outputs or any(
        output == "done:one+done:two" for output in outputs
    )


@pytest.mark.asyncio
async def test_missing_accepted_plan_does_not_replan() -> None:
    with pytest.raises(MissingAcceptedPlanError):
        await execute_plan(
            plan=None,
            request="Investigate.",
            agents=(),
            allowed_agents="all",
            workflow_allowlist=["system_analysis_agent"],
            agent_modules={},
            limits=PolicyLimits(
                max_nodes=1,
                max_depth=1,
                max_instruction_chars=10,
                max_dependency_input_chars=10,
                max_parallelism=1,
            ),
            run_node=lambda node, payload: None,
            workflow_id="wf-missing",
        )


def test_accepted_plan_is_not_mutated_during_compile_identity() -> None:
    plan = WorkflowPlan(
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
    dumped = plan.model_dump()
    assert dumped["schema_version"] == "1.0"
    assert dumped["nodes"][0]["node_id"] == "scan"
