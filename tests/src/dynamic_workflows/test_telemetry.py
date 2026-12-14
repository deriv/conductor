"""Tests for workflow and node lifecycle telemetry."""

from __future__ import annotations

import pytest

from src.dynamic_workflows.models import NodeResult, NodeStatus
from src.dynamic_workflows.telemetry import emit_node_event, emit_workflow_event


def test_node_completion_emits_correlated_lifecycle_without_payloads() -> None:
    events: list[dict[str, object]] = []
    emit_node_event(
        sink=events.append,
        workflow_id="wf-1",
        result=NodeResult(
            node_id="scan",
            agent_id="system_analysis_agent",
            status=NodeStatus.SUCCEEDED,
            output="secret prompt and logs",
        ),
        latency_ms=12.5,
        token_usage=42,
        cost_usd=0.01,
    )
    event = events[0]
    assert event["workflow_id"] == "wf-1"
    assert event["node_id"] == "scan"
    assert event["agent_id"] == "system_analysis_agent"
    assert event["status"] == NodeStatus.SUCCEEDED
    assert event["latency_ms"] == 12.5
    assert event["token_usage"] == 42
    assert event["cost_usd"] == 0.01
    blob = str(event)
    assert "secret prompt and logs" not in blob
    assert "output" not in event


def test_default_sink_logs_lifecycle_without_payloads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    logged: list[tuple[str, dict[str, object]]] = []

    def fake_info(event: str, **kwargs: object) -> None:
        logged.append((event, kwargs))

    from src.dynamic_workflows import telemetry as telemetry_mod

    monkeypatch.setattr(telemetry_mod.logger, "info", fake_info)
    emit_workflow_event(workflow_id="wf-1", status="awaiting_confirmation")
    emit_node_event(
        workflow_id="wf-1",
        result=NodeResult(
            node_id="scan",
            agent_id="system_analysis_agent",
            status=NodeStatus.SUCCEEDED,
            output="secret prompt and logs",
        ),
        latency_ms=12.5,
    )
    events = dict(logged)
    assert events["dynamic_workflow_event"]["workflow_id"] == "wf-1"
    assert events["dynamic_workflow_event"]["status"] == "awaiting_confirmation"
    assert events["dynamic_workflow_node_event"]["node_id"] == "scan"
    assert events["dynamic_workflow_node_event"]["latency_ms"] == 12.5
    assert "secret prompt and logs" not in str(logged)
    assert "output" not in events["dynamic_workflow_node_event"]


def test_failed_node_emits_error_category_without_output() -> None:
    events: list[dict[str, object]] = []
    emit_workflow_event(
        sink=events.append,
        workflow_id="wf-1",
        status="failed",
        error_category="policy_limit",
    )
    emit_node_event(
        sink=events.append,
        workflow_id="wf-1",
        result=NodeResult(
            node_id="scan",
            agent_id="system_analysis_agent",
            status=NodeStatus.FAILED,
            error_category="policy_limit",
            output="do not log this",
        ),
        latency_ms=3,
    )
    assert events[0]["error_category"] == "policy_limit"
    assert "do not log this" not in str(events)
