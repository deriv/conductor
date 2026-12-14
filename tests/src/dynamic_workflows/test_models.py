"""Unit tests for versioned dynamic-workflow plan and result contracts."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from src.dynamic_workflows.models import (
    NodeResult,
    NodeStatus,
    PolicyIssue,
    WorkflowPlan,
    WorkflowResult,
    WorkflowTaskNode,
)


def _valid_plan_payload() -> dict[str, object]:
    return {
        "schema_version": "1.0",
        "goal": "Investigate a Datadog latency spike with read-only specialists.",
        "nodes": [
            {
                "node_id": "scan_logs",
                "agent_id": "system_analysis_agent",
                "task": "Summarize matching error logs for the last hour.",
                "depends_on": [],
            },
            {
                "node_id": "correlate_metrics",
                "agent_id": "system_analysis_agent",
                "task": "Correlate the log findings with latency metrics.",
                "depends_on": ["scan_logs"],
            },
        ],
    }


def test_parses_versioned_workflow_plan_with_stable_ids_and_dependencies() -> None:
    plan = WorkflowPlan.model_validate(_valid_plan_payload())

    assert plan.schema_version == "1.0"
    assert plan.goal.startswith("Investigate")
    assert [node.node_id for node in plan.nodes] == [
        "scan_logs",
        "correlate_metrics",
    ]
    assert plan.nodes[1].depends_on == ["scan_logs"]
    assert plan.nodes[0].agent_id == "system_analysis_agent"


@pytest.mark.parametrize(
    "field",
    ["code", "import_path", "shell", "tool_name", "loop", "python"],
)
def test_rejects_unsupported_executable_plan_fields(field: str) -> None:
    payload = _valid_plan_payload()
    payload[field] = "print('injected')"

    with pytest.raises(ValidationError):
        WorkflowPlan.model_validate(payload)


@pytest.mark.parametrize(
    "field",
    ["code", "import_path", "shell", "tool_name", "loop", "python"],
)
def test_rejects_unsupported_executable_node_fields(field: str) -> None:
    payload = _valid_plan_payload()
    nodes = payload["nodes"]
    assert isinstance(nodes, list)
    first = nodes[0]
    assert isinstance(first, dict)
    first[field] = "os.system('id')"

    with pytest.raises(ValidationError):
        WorkflowPlan.model_validate(payload)


def test_node_and_workflow_results_use_explicit_statuses() -> None:
    result = WorkflowResult(
        workflow_id="wf-1",
        status="partial",
        node_results=[
            NodeResult(
                node_id="scan_logs",
                agent_id="system_analysis_agent",
                status=NodeStatus.SUCCEEDED,
                output="Found 12 matching errors.",
            ),
            NodeResult(
                node_id="correlate_metrics",
                agent_id="system_analysis_agent",
                status=NodeStatus.BLOCKED,
                error_category="dependency_failed",
            ),
        ],
        synthesis=None,
    )

    assert result.node_results[0].status is NodeStatus.SUCCEEDED
    assert result.node_results[1].status is NodeStatus.BLOCKED
    assert result.status == "partial"


def test_policy_issue_is_machine_readable() -> None:
    issue = PolicyIssue(
        code="cycle",
        message="Plan contains a cycle.",
        node_id="scan_logs",
    )

    assert issue.code == "cycle"
    assert issue.node_id == "scan_logs"


def test_task_node_requires_stable_id_and_agent() -> None:
    with pytest.raises(ValidationError):
        WorkflowTaskNode.model_validate(
            {"task": "do work", "depends_on": []},
        )
