"""Specialist node adapters and isolated node-input construction."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence

from src.config.agent_registry import AGENT_REGISTRY, AgentInfo
from src.dynamic_workflows.models import WorkflowTaskNode


class AgentLoadError(Exception):
    """Raised when a planned agent cannot be loaded from application mappings."""


class NodeAuthorizationError(Exception):
    """Raised when a planned agent fails an execution-time authorization check."""


def build_node_input(
    *,
    request: str,
    node: WorkflowTaskNode,
    dependency_outputs: Mapping[str, str],
) -> dict[str, object]:
    """Return the isolated payload for one specialist node."""
    return {
        "request": request,
        "task": node.task,
        "dependency_outputs": {
            dep: dependency_outputs[dep]
            for dep in node.depends_on
            if dep in dependency_outputs
        },
    }


def load_specialist_agent(
    agent_id: str,
    *,
    agent_modules: Mapping[str, str],
    loader: Callable[[str], object],
    allowed_agents: Sequence[str] | str | None,
    workflow_allowlist: Sequence[str],
    agents: tuple[AgentInfo, ...] | None = None,
) -> object:
    """Load a specialist only after execution-time policy rechecks."""
    catalog = agents if agents is not None else AGENT_REGISTRY
    by_id = {agent.agent_id: agent for agent in catalog}
    agent = by_id.get(agent_id)
    if agent is None or agent_id not in set(workflow_allowlist):
        raise NodeAuthorizationError(f"Agent {agent_id!r} is not allowlisted.")
    if agent.internal or not agent.read_only:
        raise NodeAuthorizationError(f"Agent {agent_id!r} is not read-only.")
    if not _authorized(agent, allowed_agents):
        raise NodeAuthorizationError(f"Caller is not authorized for {agent_id!r}.")
    import_path = agent_modules.get(agent_id)
    if not import_path:
        raise AgentLoadError(f"No application mapping for agent {agent_id!r}.")
    return loader(import_path)


def _authorized(agent: AgentInfo, allowed_agents: Sequence[str] | str | None) -> bool:
    if allowed_agents is None:
        return False
    if allowed_agents == "all":
        return True
    return agent.auth_name in set(allowed_agents)
