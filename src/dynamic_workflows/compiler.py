"""Canonical topological scheduling for accepted workflow plans."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass

from src.dynamic_workflows.models import WorkflowPlan


@dataclass(frozen=True, slots=True)
class CompiledSchedule:
    """Deterministic execution waves for an accepted DAG."""

    order: list[str]
    waves: list[list[str]]
    depth: int


def compile_plan(plan: WorkflowPlan) -> CompiledSchedule:
    """Return a stable topological schedule independent of input order."""
    nodes = {node.node_id: node for node in plan.nodes}
    adjacency: dict[str, list[str]] = {node_id: [] for node_id in nodes}
    indegree: dict[str, int] = dict.fromkeys(nodes, 0)
    for node in plan.nodes:
        for dep in node.depends_on:
            if dep in nodes:
                adjacency[dep].append(node.node_id)
                indegree[node.node_id] += 1
    for children in adjacency.values():
        children.sort()

    ready = deque(
        sorted(node_id for node_id, degree in indegree.items() if degree == 0)
    )
    remaining = dict(indegree)
    waves: list[list[str]] = []
    order: list[str] = []
    while ready:
        wave = list(ready)
        waves.append(wave)
        order.extend(wave)
        ready.clear()
        next_ready: list[str] = []
        for node_id in wave:
            for child in adjacency[node_id]:
                remaining[child] -= 1
                if remaining[child] == 0:
                    next_ready.append(child)
        ready.extend(sorted(next_ready))
    return CompiledSchedule(order=order, waves=waves, depth=len(waves))
