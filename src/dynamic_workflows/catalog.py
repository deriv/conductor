"""Caller-specific planner catalog built from the agent registry."""

from __future__ import annotations

from collections.abc import Sequence

from src.config.agent_registry import AGENT_REGISTRY, AgentInfo
from src.dynamic_workflows.models import PlannerCatalogEntry


def build_planner_catalog(
    *,
    allowed_agents: Sequence[str] | str | None,
    workflow_allowlist: Sequence[str],
    agents: tuple[AgentInfo, ...] | None = None,
) -> list[PlannerCatalogEntry]:
    """Return authorized, read-only, allowlisted agents as planner metadata."""
    catalog = agents if agents is not None else AGENT_REGISTRY
    allowlist = {agent_id for agent_id in workflow_allowlist if agent_id}
    entries: list[PlannerCatalogEntry] = []
    for agent in catalog:
        if not _is_visible(agent, allowed_agents, allowlist):
            continue
        entries.append(
            PlannerCatalogEntry(
                agent_id=agent.agent_id,
                display_name=agent.display_name,
                description=agent.description,
                capabilities=agent.capabilities,
                routing_hint=agent.routing_hint,
                keywords=agent.keywords,
                auth_name=agent.auth_name,
                read_only=agent.read_only,
            )
        )
    return entries


def _is_visible(
    agent: AgentInfo,
    allowed_agents: Sequence[str] | str | None,
    allowlist: set[str],
) -> bool:
    if agent.internal or not agent.read_only:
        return False
    if agent.agent_id not in allowlist:
        return False
    if allowed_agents is None:
        return False
    if allowed_agents == "all":
        return True
    return agent.auth_name in set(allowed_agents)
