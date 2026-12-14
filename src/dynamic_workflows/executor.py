"""Dependency-aware execution of an accepted dynamic workflow plan."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from src.config.agent_registry import AgentInfo
from src.dynamic_workflows.compiler import compile_plan
from src.dynamic_workflows.models import (
    NodeResult,
    NodeStatus,
    WorkflowPlan,
    WorkflowResult,
    WorkflowTaskNode,
)
from src.dynamic_workflows.nodes import (
    AgentLoadError,
    NodeAuthorizationError,
    build_node_input,
    load_specialist_agent,
)
from src.dynamic_workflows.policy import PolicyLimits
from src.dynamic_workflows.telemetry import emit_node_event
from src.logging import get_logger
from src.logging.sanitizer import sanitize_message_for_logging

logger = get_logger(__name__)

RunNode = Callable[[WorkflowTaskNode, dict[str, object]], Awaitable[str]]
Synthesize = Callable[..., Any]
Clock = Callable[[], float]
OnProgress = Callable[["WorkflowProgress"], Awaitable[None] | None]


@dataclass(frozen=True, slots=True)
class WorkflowProgress:
    """Live snapshot of every planned node during execution."""

    workflow_id: str
    goal: str
    node_states: list[NodeResult]


class MissingAcceptedPlanError(Exception):
    """Raised when resume or execution is attempted without an accepted plan."""


async def execute_plan(
    *,
    plan: WorkflowPlan | None,
    request: str,
    agents: tuple[AgentInfo, ...],
    allowed_agents: Sequence[str] | str | None,
    workflow_allowlist: Sequence[str],
    agent_modules: Mapping[str, str],
    limits: PolicyLimits,
    run_node: RunNode,
    workflow_id: str,
    synthesize: Synthesize | None = None,
    clock: Clock = time.monotonic,
    loader: Callable[[str], object] | None = None,
    on_progress: OnProgress | None = None,
) -> WorkflowResult:
    """Execute an immutable accepted plan with bounded parallelism."""
    if plan is None:
        raise MissingAcceptedPlanError("Accepted plan is missing.")

    started = clock()
    schedule = compile_plan(plan)
    by_id = {node.node_id: node for node in plan.nodes}
    results: dict[str, NodeResult] = {}
    outputs: dict[str, str] = {}
    semaphore = asyncio.Semaphore(limits.max_parallelism)

    def timed_out() -> bool:
        return clock() - started > limits.max_runtime_seconds

    def snapshot() -> WorkflowProgress:
        states: list[NodeResult] = []
        for node_id in schedule.order:
            node = by_id[node_id]
            states.append(
                results.get(
                    node_id,
                    NodeResult(
                        node_id=node.node_id,
                        agent_id=node.agent_id,
                        status=NodeStatus.PENDING,
                    ),
                )
            )
        return WorkflowProgress(
            workflow_id=workflow_id,
            goal=plan.goal,
            node_states=states,
        )

    async def emit() -> None:
        if on_progress is None:
            return
        try:
            maybe = on_progress(snapshot())
            if asyncio.iscoroutine(maybe):
                await maybe
        except Exception:
            logger.debug("dynamic_workflow_progress_failed", workflow_id=workflow_id)

    def record(result: NodeResult, *, latency_ms: float | None = None) -> None:
        results[result.node_id] = result
        emit_node_event(
            workflow_id=workflow_id,
            result=result,
            latency_ms=latency_ms,
        )

    def mark_blocked(node_id: str, category: str) -> None:
        node = by_id[node_id]
        record(
            NodeResult(
                node_id=node.node_id,
                agent_id=node.agent_id,
                status=NodeStatus.BLOCKED,
                error_category=category,
            )
        )

    for wave in schedule.waves:
        if timed_out():
            for node_id in schedule.order:
                if node_id not in results:
                    mark_blocked(node_id, "policy_limit")
            break

        async def _run(node_id: str) -> None:
            node = by_id[node_id]
            if any(
                results.get(dep) is None
                or results[dep].status is not NodeStatus.SUCCEEDED
                for dep in node.depends_on
            ):
                mark_blocked(node_id, "dependency_failed")
                return
            if timed_out():
                mark_blocked(node_id, "policy_limit")
                return
            record(
                NodeResult(
                    node_id=node.node_id,
                    agent_id=node.agent_id,
                    status=NodeStatus.RUNNING,
                )
            )
            await emit()
            node_started = clock()
            try:
                load_specialist_agent(
                    node.agent_id,
                    agent_modules=agent_modules,
                    loader=loader or (lambda path: path),
                    allowed_agents=allowed_agents,
                    workflow_allowlist=workflow_allowlist,
                    agents=agents,
                )
                payload = build_node_input(
                    request=request,
                    node=node,
                    dependency_outputs=outputs,
                )
                async with semaphore:
                    output = await run_node(node, payload)
            except NodeAuthorizationError:
                record(
                    NodeResult(
                        node_id=node.node_id,
                        agent_id=node.agent_id,
                        status=NodeStatus.FAILED,
                        error_category="unauthorized_agent",
                    ),
                    latency_ms=(clock() - node_started) * 1000,
                )
                await emit()
                return
            except AgentLoadError:
                record(
                    NodeResult(
                        node_id=node.node_id,
                        agent_id=node.agent_id,
                        status=NodeStatus.FAILED,
                        error_category="agent_load",
                    ),
                    latency_ms=(clock() - node_started) * 1000,
                )
                await emit()
                return
            except Exception as exc:
                logger.error(
                    "dynamic_workflow_node_failed",
                    workflow_id=workflow_id,
                    node_id=node.node_id,
                    agent_id=node.agent_id,
                    error_type=type(exc).__name__,
                    error_message=sanitize_message_for_logging(str(exc)),
                )
                record(
                    NodeResult(
                        node_id=node.node_id,
                        agent_id=node.agent_id,
                        status=NodeStatus.FAILED,
                        error_category="node_failed",
                    ),
                    latency_ms=(clock() - node_started) * 1000,
                )
                await emit()
                return
            outputs[node_id] = str(output)
            record(
                NodeResult(
                    node_id=node.node_id,
                    agent_id=node.agent_id,
                    status=NodeStatus.SUCCEEDED,
                    output=str(output),
                ),
                latency_ms=(clock() - node_started) * 1000,
            )
            await emit()

        await asyncio.gather(*(_run(node_id) for node_id in wave))
        await emit()

    await emit()

    ordered = [results[node_id] for node_id in schedule.order if node_id in results]
    succeeded = [item for item in ordered if item.status is NodeStatus.SUCCEEDED]
    if not succeeded:
        status = "failed"
        synthesis = None
    elif any(item.status is not NodeStatus.SUCCEEDED for item in ordered):
        status = "partial"
        synthesis = None
    else:
        status = "succeeded"
        synthesis = (
            synthesize(request=request, node_results=ordered)
            if synthesize is not None
            else None
        )
    return WorkflowResult(
        workflow_id=workflow_id,
        status=status,
        node_results=ordered,
        synthesis=synthesis,
    )
