"""Focused ADK 2.8 compatibility checks for dynamic workflow primitives."""

from __future__ import annotations

import asyncio

import pytest
from google.adk import Workflow
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.adk.workflow import node
from google.genai import types


@node(name="echo_a")
def echo_a(node_input: str) -> str:
    return f"a:{node_input}"


@node(name="echo_b")
def echo_b(node_input: str) -> str:
    return f"b:{node_input}"


@node(name="orchestrator", rerun_on_resume=True)
async def orchestrator(ctx, node_input: str) -> list[str]:
    return list(
        await asyncio.gather(
            ctx.run_node(echo_a, node_input),
            ctx.run_node(echo_b, node_input),
        )
    )


@pytest.mark.asyncio
async def test_adk_dynamic_nodes_run_concurrently_with_session_service() -> None:
    workflow = Workflow(name="compat_workflow", edges=[("START", orchestrator)])
    session_service = InMemorySessionService()
    runner = Runner(
        app_name="compat_workflow",
        agent=workflow,
        session_service=session_service,
    )
    session = await session_service.create_session(
        app_name="compat_workflow",
        user_id="tester",
    )
    outputs: list[object] = []
    async for event in runner.run_async(
        user_id="tester",
        session_id=session.id,
        new_message=types.Content(role="user", parts=[types.Part(text="ping")]),
    ):
        if getattr(event, "output", None) is not None:
            outputs.append(event.output)

    assert "a:ping" in outputs
    assert "b:ping" in outputs
    assert ["a:ping", "b:ping"] in outputs or ["b:ping", "a:ping"] in outputs
