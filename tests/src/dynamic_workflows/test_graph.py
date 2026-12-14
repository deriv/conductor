"""Tests for Mermaid rendering of workflow plans."""

from __future__ import annotations

from src.dynamic_workflows.graph import render_mermaid
from src.dynamic_workflows.models import WorkflowPlan, WorkflowTaskNode


def test_render_mermaid_includes_nodes_and_dependencies() -> None:
    plan = WorkflowPlan(
        schema_version="1.0",
        goal="Investigate checkout latency.",
        nodes=[
            WorkflowTaskNode(
                node_id="scan",
                agent_id="system_analysis_agent",
                task="Inspect logs.",
            ),
            WorkflowTaskNode(
                node_id="correlate",
                agent_id="system_analysis_agent",
                task="Correlate metrics.",
                depends_on=["scan"],
            ),
        ],
    )
    graph = render_mermaid(plan)
    assert graph.startswith("flowchart TD")
    assert "scan" in graph
    assert "correlate" in graph
    assert "scan --> correlate" in graph
