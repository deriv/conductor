"""Workflow and node lifecycle telemetry without prompt or output payloads."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from src.dynamic_workflows.models import NodeResult, NodeStatus
from src.logging import get_logger

logger = get_logger(__name__)

Sink = Callable[[dict[str, Any]], None]


def _log_event(name: str, event: dict[str, Any]) -> None:
    logger.info(name, **event)


def emit_workflow_event(
    *,
    sink: Sink | None = None,
    workflow_id: str,
    status: str,
    error_category: str | None = None,
) -> None:
    """Emit a workflow-level lifecycle event."""
    event: dict[str, Any] = {
        "workflow_id": workflow_id,
        "status": status,
    }
    if error_category:
        event["error_category"] = error_category
    if sink is not None:
        sink(event)
        return
    _log_event("dynamic_workflow_event", event)


def emit_node_event(
    *,
    sink: Sink | None = None,
    workflow_id: str,
    result: NodeResult,
    latency_ms: float | None = None,
    token_usage: int | None = None,
    cost_usd: float | None = None,
) -> None:
    """Emit a node-level lifecycle event without prompts or outputs."""
    event: dict[str, Any] = {
        "workflow_id": workflow_id,
        "node_id": result.node_id,
        "agent_id": result.agent_id,
        "status": result.status
        if isinstance(result.status, NodeStatus)
        else result.status,
    }
    if result.error_category:
        event["error_category"] = result.error_category
    if latency_ms is not None:
        event["latency_ms"] = latency_ms
    if token_usage is not None:
        event["token_usage"] = token_usage
    if cost_usd is not None:
        event["cost_usd"] = cost_usd
    if sink is not None:
        sink(event)
        return
    _log_event("dynamic_workflow_node_event", event)
