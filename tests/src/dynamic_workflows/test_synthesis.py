"""Tests for grounded workflow synthesis."""

from __future__ import annotations

from src.dynamic_workflows.models import NodeResult, NodeStatus
from src.dynamic_workflows.synthesis import synthesize_workflow


def test_complete_results_are_grounded_in_node_outputs() -> None:
    text = synthesize_workflow(
        request="Why is checkout latency up?",
        node_results=[
            NodeResult(
                node_id="scan",
                agent_id="system_analysis_agent",
                status=NodeStatus.SUCCEEDED,
                output="Found 12 matching errors.",
            )
        ],
    )
    assert "Found 12 matching errors." in text
    assert "failed" not in text.lower()


def test_partial_results_distinguish_missing_work() -> None:
    text = synthesize_workflow(
        request="Investigate both branches.",
        node_results=[
            NodeResult(
                node_id="ok",
                agent_id="orders_investigation_agent",
                status=NodeStatus.SUCCEEDED,
                output="Orders path is healthy.",
            ),
            NodeResult(
                node_id="failing",
                agent_id="system_analysis_agent",
                status=NodeStatus.FAILED,
                error_category="node_failed",
            ),
            NodeResult(
                node_id="blocked",
                agent_id="system_analysis_agent",
                status=NodeStatus.BLOCKED,
                error_category="dependency_failed",
            ),
        ],
    )
    assert "Orders path is healthy." in text
    assert "failing" in text
    assert "blocked" in text
    assert "completed evidence" not in text.lower() or "missing" in text.lower()
