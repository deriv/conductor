"""Deterministic structural and authorization policy for workflow plans."""

from __future__ import annotations

from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass

from src.config.agent_registry import AGENT_REGISTRY, AgentInfo
from src.dynamic_workflows.models import (
    PolicyIssue,
    PolicyResult,
    WorkflowPlan,
    WorkflowTaskNode,
)

SUPPORTED_SCHEMA_VERSION = "1.0"


@dataclass(frozen=True, slots=True)
class PolicyLimits:
    """Hard execution bounds for a dynamic workflow plan."""

    max_nodes: int
    max_depth: int
    max_instruction_chars: int
    max_dependency_input_chars: int
    max_parallelism: int
    max_runtime_seconds: int = 900


def validate_plan(
    plan: WorkflowPlan,
    *,
    allowed_agents: Sequence[str] | str | None,
    workflow_allowlist: Sequence[str],
    limits: PolicyLimits,
    agents: tuple[AgentInfo, ...] | None = None,
) -> PolicyResult:
    """Reject unsafe or unbounded plans before any specialist is invoked."""
    catalog = agents if agents is not None else AGENT_REGISTRY
    issues: list[PolicyIssue] = []
    issues.extend(_schema_issues(plan))
    issues.extend(_structure_issues(plan, limits))
    issues.extend(_agent_issues(plan, catalog, allowed_agents, workflow_allowlist))
    if issues:
        return PolicyResult(accepted=False, issues=issues, plan=None)
    return PolicyResult(accepted=True, issues=[], plan=plan)


def _schema_issues(plan: WorkflowPlan) -> list[PolicyIssue]:
    if plan.schema_version != SUPPORTED_SCHEMA_VERSION:
        return [
            PolicyIssue(
                code="unsupported_schema",
                message=f"Unsupported schema version {plan.schema_version!r}.",
            )
        ]
    return []


def _structure_issues(plan: WorkflowPlan, limits: PolicyLimits) -> list[PolicyIssue]:
    issues: list[PolicyIssue] = []
    if not plan.nodes:
        issues.append(PolicyIssue(code="empty_plan", message="Plan has no task nodes."))
        return issues
    if len(plan.nodes) > limits.max_nodes:
        issues.append(
            PolicyIssue(
                code="max_nodes",
                message=f"Plan has {len(plan.nodes)} nodes; max is {limits.max_nodes}.",
            )
        )

    seen: set[str] = set()
    ids = [node.node_id for node in plan.nodes]
    id_set = set(ids)
    for node in plan.nodes:
        if node.node_id in seen:
            issues.append(
                PolicyIssue(
                    code="duplicate_node_id",
                    message=f"Duplicate node ID {node.node_id!r}.",
                    node_id=node.node_id,
                )
            )
        seen.add(node.node_id)
        if len(node.task) > limits.max_instruction_chars:
            issues.append(
                PolicyIssue(
                    code="max_instruction_chars",
                    message="Task instruction exceeds the configured character limit.",
                    node_id=node.node_id,
                )
            )
        for dep in node.depends_on:
            if dep not in id_set:
                issues.append(
                    PolicyIssue(
                        code="unknown_dependency",
                        message=f"Node {node.node_id!r} depends on unknown {dep!r}.",
                        node_id=node.node_id,
                    )
                )

    adjacency, indegree = _graph(plan.nodes)
    if _has_cycle(adjacency, indegree, id_set):
        issues.append(PolicyIssue(code="cycle", message="Plan contains a cycle."))
    depth = _max_depth(plan.nodes)
    if depth > limits.max_depth:
        issues.append(
            PolicyIssue(
                code="max_depth",
                message=f"Plan depth {depth} exceeds max {limits.max_depth}.",
            )
        )
    widest = _widest_wave(plan.nodes)
    if widest > limits.max_parallelism:
        issues.append(
            PolicyIssue(
                code="max_parallelism",
                message=(
                    f"Ready wave of {widest} nodes exceeds max "
                    f"parallelism {limits.max_parallelism}."
                ),
            )
        )
    return issues


def _agent_issues(
    plan: WorkflowPlan,
    catalog: tuple[AgentInfo, ...],
    allowed_agents: Sequence[str] | str | None,
    workflow_allowlist: Sequence[str],
) -> list[PolicyIssue]:
    by_id = {agent.agent_id: agent for agent in catalog}
    allowlist = set(workflow_allowlist)
    issues: list[PolicyIssue] = []
    for node in plan.nodes:
        agent = by_id.get(node.agent_id)
        if agent is None:
            issues.append(
                PolicyIssue(
                    code="unknown_agent",
                    message=f"Unknown agent {node.agent_id!r}.",
                    node_id=node.node_id,
                )
            )
            continue
        if agent.internal or node.agent_id not in allowlist:
            issues.append(
                PolicyIssue(
                    code="unknown_agent",
                    message=f"Agent {node.agent_id!r} is not in the workflow allowlist.",
                    node_id=node.node_id,
                )
            )
            continue
        if not agent.read_only:
            issues.append(
                PolicyIssue(
                    code="write_capable_agent",
                    message=f"Agent {node.agent_id!r} is not read-only.",
                    node_id=node.node_id,
                )
            )
            continue
        if not _authorized(agent, allowed_agents):
            issues.append(
                PolicyIssue(
                    code="unauthorized_agent",
                    message=f"Caller is not authorized for {node.agent_id!r}.",
                    node_id=node.node_id,
                )
            )
    return issues


def _authorized(agent: AgentInfo, allowed_agents: Sequence[str] | str | None) -> bool:
    if allowed_agents is None:
        return False
    if allowed_agents == "all":
        return True
    return agent.auth_name in set(allowed_agents)


def _graph(
    nodes: list[WorkflowTaskNode],
) -> tuple[dict[str, list[str]], dict[str, int]]:
    adjacency: dict[str, list[str]] = {node.node_id: [] for node in nodes}
    indegree: dict[str, int] = {node.node_id: 0 for node in nodes}
    id_set = set(indegree)
    for node in nodes:
        for dep in node.depends_on:
            if dep in id_set:
                adjacency[dep].append(node.node_id)
                indegree[node.node_id] += 1
    return adjacency, indegree


def _has_cycle(
    adjacency: dict[str, list[str]],
    indegree: dict[str, int],
    ids: set[str],
) -> bool:
    remaining = dict(indegree)
    queue = deque(node_id for node_id, degree in remaining.items() if degree == 0)
    seen = 0
    while queue:
        current = queue.popleft()
        seen += 1
        for child in adjacency[current]:
            remaining[child] -= 1
            if remaining[child] == 0:
                queue.append(child)
    return seen != len(ids)


def _max_depth(nodes: list[WorkflowTaskNode]) -> int:
    by_id = {node.node_id: node for node in nodes}
    memo: dict[str, int] = {}

    def depth_of(node_id: str, stack: set[str]) -> int:
        if node_id in memo:
            return memo[node_id]
        if node_id in stack:
            return 0
        node = by_id.get(node_id)
        if node is None:
            return 0
        stack.add(node_id)
        parent_depth = max(
            (depth_of(dep, stack) for dep in node.depends_on if dep in by_id),
            default=0,
        )
        stack.remove(node_id)
        memo[node_id] = parent_depth + 1
        return memo[node_id]

    return max((depth_of(node.node_id, set()) for node in nodes), default=0)


def _widest_wave(nodes: list[WorkflowTaskNode]) -> int:
    adjacency, indegree = _graph(nodes)
    remaining = dict(indegree)
    ready = [node_id for node_id, degree in remaining.items() if degree == 0]
    widest = len(ready)
    while ready:
        widest = max(widest, len(ready))
        next_ready: list[str] = []
        for node_id in ready:
            for child in adjacency[node_id]:
                remaining[child] -= 1
                if remaining[child] == 0:
                    next_ready.append(child)
        ready = next_ready
    return widest
