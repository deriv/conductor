"""Opt-in Slack tool for constrained dynamic agent workflows."""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any

from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types
from pydantic import ValidationError

from src.config.agent_registry import AGENT_REGISTRY
from src.config.settings import Settings
from src.config.settings import settings as app_settings
from src.dynamic_workflows.catalog import build_planner_catalog
from src.dynamic_workflows.executor import execute_plan
from src.dynamic_workflows.graph import render_mermaid
from src.dynamic_workflows.models import (
    PlannerCatalogEntry,
    PolicyIssue,
    WorkflowPlan,
    WorkflowResult,
    WorkflowTaskNode,
)
from src.dynamic_workflows.planner import (
    PlanningError,
    build_planner_agent,
    plan_workflow,
)
from src.dynamic_workflows.policy import PolicyLimits
from src.dynamic_workflows.progress import SlackWorkflowProgress
from src.dynamic_workflows.synthesis import synthesize_workflow
from src.dynamic_workflows.telemetry import emit_workflow_event
from src.logging import bind_log_context, get_logger
from src.tools.authz import require_access

Planner = Callable[..., Awaitable[WorkflowPlan]]
Executor = Callable[..., Awaitable[WorkflowResult]]

logger = get_logger(__name__)
_PENDING_TTL_SECONDS = 30 * 60


@dataclass(frozen=True, slots=True)
class _PendingWorkflow:
    workflow_id: str
    request: str
    plan: WorkflowPlan
    allowed_agents: Sequence[str] | str
    created_at: float


_PENDING_WORKFLOWS: dict[str, _PendingWorkflow] = {}


def clear_pending_workflows() -> None:
    """Drop all stored plans. Tests use this to isolate cases."""
    _PENDING_WORKFLOWS.clear()


def _store_pending(
    workflow_id: str,
    *,
    request: str,
    plan: WorkflowPlan,
    allowed_agents: Sequence[str] | str,
) -> None:
    now = time.monotonic()
    expired = [
        key
        for key, pending in _PENDING_WORKFLOWS.items()
        if now - pending.created_at > _PENDING_TTL_SECONDS
    ]
    for key in expired:
        _PENDING_WORKFLOWS.pop(key, None)
    _PENDING_WORKFLOWS[workflow_id] = _PendingWorkflow(
        workflow_id=workflow_id,
        request=request,
        plan=plan,
        allowed_agents=allowed_agents,
        created_at=now,
    )


def _pop_pending(workflow_id: str) -> _PendingWorkflow | None:
    pending = _PENDING_WORKFLOWS.get(workflow_id)
    if pending is None:
        return None
    if time.monotonic() - pending.created_at > _PENDING_TTL_SECONDS:
        _PENDING_WORKFLOWS.pop(workflow_id, None)
        return None
    return _PENDING_WORKFLOWS.pop(workflow_id)


def _slack_progress_reporter(
    settings: Settings,
) -> SlackWorkflowProgress | None:
    """Build a Slack plan-block reporter when thread context is available."""
    if not settings.SLACK_BOT_TOKEN:
        return None
    try:
        from slack_sdk import WebClient

        from slack_orchestrator.callbacks.authorization_callback import (
            get_channel_id_from_context,
            get_thread_id_from_context,
        )
    except ImportError:
        return None
    channel_id = get_channel_id_from_context()
    thread_ts = get_thread_id_from_context()
    if not channel_id or not thread_ts:
        return None
    return SlackWorkflowProgress(
        client=WebClient(token=settings.SLACK_BOT_TOKEN),
        channel_id=channel_id,
        thread_ts=thread_ts,
        status_enabled=settings.SLACK_STATUS_ENABLED,
    )


def _bind_workflow_log_context(workflow_id: str) -> None:
    """Attach Slack thread identity already stored in request context."""
    try:
        from slack_orchestrator.callbacks.authorization_callback import (
            get_channel_id_from_context,
            get_slack_user_id_from_context,
            get_thread_id_from_context,
        )
    except ImportError:
        bind_log_context(
            run_id=workflow_id,
            entrypoint="dynamic_workflow",
        )
        return
    bind_log_context(
        session_id=get_thread_id_from_context(),
        channel_id=get_channel_id_from_context(),
        slack_user_id=get_slack_user_id_from_context(),
        app_name="slack_orchestrator",
        entrypoint="dynamic_workflow",
        run_id=workflow_id,
    )


def _limits_from_settings(settings: Settings) -> PolicyLimits:
    return PolicyLimits(
        max_nodes=settings.DYNAMIC_WORKFLOWS_MAX_NODES,
        max_depth=settings.DYNAMIC_WORKFLOWS_MAX_DEPTH,
        max_instruction_chars=settings.DYNAMIC_WORKFLOWS_MAX_INSTRUCTION_CHARS,
        max_dependency_input_chars=settings.DYNAMIC_WORKFLOWS_MAX_DEPENDENCY_INPUT_CHARS,
        max_parallelism=settings.DYNAMIC_WORKFLOWS_MAX_PARALLELISM,
        max_runtime_seconds=settings.DYNAMIC_WORKFLOWS_MAX_RUNTIME_SECONDS,
    )


def _planner_user_message(
    request: str,
    catalog: Sequence[PlannerCatalogEntry],
    feedback: list[PolicyIssue] | None,
) -> str:
    payload = {
        "request": request,
        "catalog": [entry.model_dump() for entry in catalog],
    }
    if feedback:
        payload["policy_feedback"] = [issue.model_dump() for issue in feedback]
    return json.dumps(payload, ensure_ascii=False)


def _specialist_user_message(payload: dict[str, object]) -> str:
    return json.dumps(
        {
            "request": payload.get("request", ""),
            "task": payload.get("task", ""),
            "dependency_outputs": payload.get("dependency_outputs", {}),
        },
        ensure_ascii=False,
    )


def _event_text(event: Any) -> str:
    content = getattr(event, "content", None)
    if content is None:
        return ""
    parts = getattr(content, "parts", None) or []
    texts: list[str] = []
    for part in parts:
        if getattr(part, "thought", False):
            continue
        text = getattr(part, "text", None)
        if text:
            texts.append(text)
    return "\n".join(texts)


async def _run_agent_text(*, agent: Any, app_name: str, message: str) -> str:
    runner = Runner(
        app_name=app_name,
        agent=agent,
        session_service=InMemorySessionService(),
    )
    session = await runner.session_service.create_session(
        app_name=app_name,
        user_id="dynamic-workflow",
    )
    last_text = ""
    try:
        async for event in runner.run_async(
            user_id=session.user_id,
            session_id=session.id,
            new_message=types.Content(
                role="user",
                parts=[types.Part.from_text(text=message)],
            ),
        ):
            text = _event_text(event)
            if text:
                last_text = text
    finally:
        await runner.close()
    return last_text.strip()


async def _propose_plan_with_agent(
    request: str,
    catalog: Sequence[PlannerCatalogEntry],
    feedback: list[PolicyIssue] | None,
) -> WorkflowPlan:
    """Ask the structured planner agent for a WorkflowPlan."""
    raw = await _run_agent_text(
        agent=build_planner_agent(),
        app_name="dynamic_workflow_planner",
        message=_planner_user_message(request, catalog, feedback),
    )
    if raw.startswith("```"):
        raw = raw.strip("`")
        if raw.startswith("json"):
            raw = raw[4:]
        raw = raw.strip()
    try:
        return WorkflowPlan.model_validate_json(raw)
    except ValidationError:
        raise
    except Exception as exc:
        raise ValidationError.from_exception_data("WorkflowPlan", []) from exc


async def _run_specialist_node(
    node: WorkflowTaskNode, payload: dict[str, object]
) -> str:
    """Run one allowlisted specialist and return its text output."""
    from src.app.application import load_root_agent

    import_path = app_settings.DYNAMIC_WORKFLOWS_AGENT_MODULES.get(node.agent_id)
    if not import_path:
        raise RuntimeError(f"No application mapping for agent {node.agent_id!r}.")
    agent = load_root_agent(import_path)
    return await _run_agent_text(
        agent=agent,
        app_name=node.agent_id,
        message=_specialist_user_message(payload),
    )


def _plan_preview(workflow_id: str, plan: WorkflowPlan) -> dict[str, Any]:
    return {
        "ok": True,
        "workflow_id": workflow_id,
        "status": "awaiting_confirmation",
        "goal": plan.goal,
        "graph": render_mermaid(plan),
        "nodes": [
            {
                "node_id": node.node_id,
                "agent_id": node.agent_id,
                "task": node.task,
                "depends_on": list(node.depends_on),
            }
            for node in plan.nodes
        ],
        "confirmation": (
            "Show the graph to the user and ask Yes/Confirm before executing. "
            "Then call this tool again with the same workflow_id and confirmed=true."
        ),
    }


async def _execute_pending(
    pending: _PendingWorkflow,
    *,
    cfg: Settings,
    allowed_agents: Sequence[str] | str,
    executor: Executor | None,
) -> dict[str, Any]:
    if pending.allowed_agents != allowed_agents:
        logger.warning(
            "dynamic_workflow_confirmation_auth_mismatch",
            workflow_id=pending.workflow_id,
        )
        return {
            "ok": False,
            "error": "unauthorized",
            "workflow_id": pending.workflow_id,
        }
    limits = _limits_from_settings(cfg)
    if executor is None:
        result = await execute_plan(
            plan=pending.plan,
            request=pending.request,
            agents=AGENT_REGISTRY,
            allowed_agents=allowed_agents,
            workflow_allowlist=cfg.DYNAMIC_WORKFLOWS_ALLOWED_AGENT_IDS,
            agent_modules=cfg.DYNAMIC_WORKFLOWS_AGENT_MODULES,
            limits=limits,
            run_node=_run_specialist_node,
            workflow_id=pending.workflow_id,
            on_progress=_slack_progress_reporter(cfg),
        )
    else:
        result = await executor(
            plan=pending.plan,
            request=pending.request,
            workflow_id=pending.workflow_id,
        )
    synthesis = result.synthesis or synthesize_workflow(
        request=pending.request,
        node_results=result.node_results,
    )
    emit_workflow_event(
        workflow_id=result.workflow_id,
        status=result.status,
    )
    return {
        "ok": True,
        "workflow_id": result.workflow_id,
        "status": result.status,
        "synthesis": synthesis,
        "node_results": [item.model_dump() for item in result.node_results],
    }


async def run_dynamic_workflow(
    request: str,
    *,
    workflow_id: str | None = None,
    confirmed: bool = False,
    settings: Settings | None = None,
    allowed_agents: Sequence[str] | str | None = None,
    planner: Planner | None = None,
    executor: Executor | None = None,
) -> dict[str, Any]:
    """Plan a constrained read-only workflow, then execute it after confirmation."""
    cfg = settings or app_settings
    if not cfg.DYNAMIC_WORKFLOWS_ENABLED:
        emit_workflow_event(
            workflow_id="disabled",
            status="feature_disabled",
        )
        return {"ok": False, "error": "feature_disabled"}

    if confirmed:
        if not workflow_id:
            return {"ok": False, "error": "confirmation_required"}
        _bind_workflow_log_context(workflow_id)
        if allowed_agents is None:
            logger.warning(
                "dynamic_workflow_missing_authorization",
                workflow_id=workflow_id,
            )
            return {
                "ok": False,
                "error": "unauthorized",
                "workflow_id": workflow_id,
            }
        pending = _pop_pending(workflow_id)
        if pending is None:
            logger.warning(
                "dynamic_workflow_missing_pending_plan",
                workflow_id=workflow_id,
            )
            return {
                "ok": False,
                "error": "confirmation_required",
                "workflow_id": workflow_id,
            }
        return await _execute_pending(
            pending,
            cfg=cfg,
            allowed_agents=allowed_agents,
            executor=executor,
        )

    workflow_id = f"wf-{uuid.uuid4().hex[:12]}"
    _bind_workflow_log_context(workflow_id)
    if allowed_agents is None:
        logger.warning(
            "dynamic_workflow_missing_authorization",
            workflow_id=workflow_id,
        )
        return {
            "ok": False,
            "error": "unauthorized",
            "workflow_id": workflow_id,
        }
    effective_allowed: Sequence[str] | str = allowed_agents
    catalog = build_planner_catalog(
        allowed_agents=effective_allowed,
        workflow_allowlist=cfg.DYNAMIC_WORKFLOWS_ALLOWED_AGENT_IDS,
    )
    limits = _limits_from_settings(cfg)
    if not catalog:
        logger.warning(
            "dynamic_workflow_empty_catalog",
            workflow_id=workflow_id,
        )
        return {
            "ok": False,
            "error": "planning_failed",
            "detail": "empty_catalog",
            "workflow_id": workflow_id,
        }

    try:
        if planner is not None:
            plan = await planner(
                request=request,
                allowed_agents=effective_allowed,
                catalog=catalog,
            )
        else:
            plan = await plan_workflow(
                request=request,
                catalog=catalog,
                agents=AGENT_REGISTRY,
                allowed_agents=effective_allowed,
                workflow_allowlist=cfg.DYNAMIC_WORKFLOWS_ALLOWED_AGENT_IDS,
                limits=limits,
                propose_plan=_propose_plan_with_agent,
                max_attempts=cfg.DYNAMIC_WORKFLOWS_MAX_PLANNING_ATTEMPTS,
            )
    except PlanningError:
        logger.warning(
            "dynamic_workflow_planning_failed",
            workflow_id=workflow_id,
        )
        emit_workflow_event(
            workflow_id=workflow_id,
            status="failed",
            error_category="planning_failed",
        )
        return {
            "ok": False,
            "error": "planning_failed",
            "workflow_id": workflow_id,
        }

    _store_pending(
        workflow_id,
        request=request,
        plan=plan,
        allowed_agents=effective_allowed,
    )
    emit_workflow_event(
        workflow_id=workflow_id,
        status="awaiting_confirmation",
    )
    return _plan_preview(workflow_id, plan)


@require_access(level="read")
async def run_dynamic_agent_workflow(
    request: str,
    workflow_id: str | None = None,
    confirmed: bool = False,
) -> dict[str, Any]:
    """Plan a constrained read-only multi-agent workflow, then run it after confirmation.

    First call: pass only ``request``. The tool returns a Mermaid graph and a
    ``workflow_id`` with status ``awaiting_confirmation``. Show that graph to
    the user and ask Yes/Confirm. Do not execute specialists yet.

    Second call: after the user confirms, pass the same ``request``, the
    returned ``workflow_id``, and ``confirmed=true``.

    Use this only for decomposable read-only investigations that benefit from
    more than one authorized specialist. Do not use it for write, merge,
    deploy, or approval-gated work, and do not generate code to execute.

    Args:
        request: The user's original request.
        workflow_id: ID returned by the planning call. Required to execute.
        confirmed: True only after the user has approved the shown graph.

    Returns:
        A planning preview, or a grounded synthesis after confirmation.

    """
    from slack_orchestrator.callbacks.authorization_callback import (
        get_allowed_agents_from_context,
    )

    return await run_dynamic_workflow(
        request,
        workflow_id=workflow_id,
        confirmed=confirmed,
        allowed_agents=get_allowed_agents_from_context(),
    )
