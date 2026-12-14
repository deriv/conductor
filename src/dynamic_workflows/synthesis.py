"""Grounded synthesis from recorded workflow node results."""

from __future__ import annotations

from collections.abc import Sequence

from src.dynamic_workflows.models import NodeResult, NodeStatus


def synthesize_workflow(
    *,
    request: str,
    node_results: Sequence[NodeResult],
) -> str:
    """Return one response grounded only in recorded node outcomes."""
    succeeded = [item for item in node_results if item.status is NodeStatus.SUCCEEDED]
    failed = [item for item in node_results if item.status is NodeStatus.FAILED]
    blocked = [item for item in node_results if item.status is NodeStatus.BLOCKED]
    lines = [f"Request: {request}", "", "Findings:"]
    if succeeded:
        for item in succeeded:
            lines.append(f"- {item.node_id}: {item.output}")
    else:
        lines.append("- No successful node outputs were recorded.")
    if failed or blocked:
        lines.extend(["", "Missing or failed work:"])
        for item in failed:
            lines.append(
                f"- {item.node_id} failed ({item.error_category or 'unknown'})."
            )
        for item in blocked:
            lines.append(
                f"- {item.node_id} was blocked ({item.error_category or 'unknown'})."
            )
    return "\n".join(lines)
