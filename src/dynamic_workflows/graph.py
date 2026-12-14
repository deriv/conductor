"""Render an accepted workflow plan as a Mermaid flowchart."""

from __future__ import annotations

from src.dynamic_workflows.compiler import compile_plan
from src.dynamic_workflows.models import WorkflowPlan


def render_mermaid(plan: WorkflowPlan) -> str:
    """Return a Mermaid flowchart for *plan*."""
    schedule = compile_plan(plan)
    lines = ["flowchart TD", f'    start["{_escape(plan.goal)}"]']
    by_id = {node.node_id: node for node in plan.nodes}
    if schedule.order:
        first = schedule.order[0]
        lines.append(f"    start --> {first}")
    for node_id in schedule.order:
        node = by_id[node_id]
        label = f"{node.node_id}\\n{node.agent_id}"
        lines.append(f'    {node.node_id}["{_escape(label)}"]')
        for dep in node.depends_on:
            if dep in by_id:
                lines.append(f"    {dep} --> {node.node_id}")
    return "\n".join(lines)


def _escape(text: str) -> str:
    return text.replace('"', "'").replace("\n", " ")
