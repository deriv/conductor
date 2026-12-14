"""Lazy Slack orchestrator specialists.

Importing every specialist at orchestrator module load pulls MCP clients and
LiteLLM into RSS 24/7. Stubs expose name + description for ``transfer_to_agent``;
the real agent is imported on first transfer and cached.
"""

from __future__ import annotations

import importlib
from collections.abc import AsyncGenerator
from typing import Any

from google.adk.agents import Agent, BaseAgent
from google.adk.agents.invocation_context import InvocationContext
from google.adk.events import Event

from src.adk.handback import HANDBACK_PROMPT_TEMPLATE
from src.config.agent_availability import is_agent_available
from src.config.agent_registry import AGENT_REGISTRY
from src.logging import get_logger
from src.utils.lazy_agent_registry import LazyAgentRegistry, _PendingAgent

logger = get_logger(__name__)

# ADK ``agent.name`` → (module, attr). Order matches the historic eager list.
_SPECIALIST_LOADERS: tuple[tuple[str, str, str], ...] = (
    ("business_rules_agent", "business_rules.agent", "root_agent"),
    (
        "business_rules_readonly_agent",
        "business_read_only.agents.business_agent",
        "business_read_only_agent",
    ),
    ("api_builder_readonly_agent", "api_builder_read_only.agent", "root_agent"),
    ("code_review_agent", "code_reviewer.agent", "root_agent"),
    ("security_review_agent", "security_reviewer.agent", "root_agent"),
    ("api_builder_agent", "api_builder.agent", "root_agent"),
    ("web_quality_automation_engineer", "discovery_agent.agent", "agent"),
    ("release_automation_agent", "release_automation_agent.agent", "root_agent"),
    ("system_analysis_agent", "system_analysis_agent.agent", "root_agent"),
    ("issue_to_pr_agent", "issue_to_pr_agent.agent", "root_agent"),
    ("spec_agent", "spec_agent.agent", "root_agent"),
    ("spec_coder_agent", "spec_coder_agent.agent", "root_agent"),
    ("bughunt_agent", "bughunt_agent.agent", "root_agent"),
    ("github_project_agent", "github_project_agent.agent", "root_agent"),
    ("api_agent", "api_agent.agent", "root_agent"),
    ("modify_pr_agent", "modify_pr_agent.agent", "root_agent"),
)

_registry = LazyAgentRegistry()
for _adk_name, _module, _attr in _SPECIALIST_LOADERS:

    def _loader(module: str = _module, attr: str = _attr) -> Any:
        return getattr(importlib.import_module(module), attr)

    _registry.register(_adk_name, _loader, fail_loud=True)

_DESCRIPTIONS: dict[str, str] = {
    info.agent_id: info.description for info in AGENT_REGISTRY
}
_DESCRIPTIONS.setdefault(
    "web_quality_automation_engineer",
    _DESCRIPTIONS.get("discovery_agent", "Web Quality Automation Engineer"),
)
_DESCRIPTIONS.setdefault(
    "modify_pr_agent",
    "Implements follow-up changes on an existing pull request.",
)


class LazySpecialistAgent(BaseAgent):
    """Materialize inside execution, after ADK has compiled its routing graph.

    Replacing an LLM placeholder in sub_agents after graph compilation can still
    execute the old placeholder node. A custom agent forwards to the real agent
    even on the first transfer, while keeping startup lazy.
    """

    async def _run_async_impl(self, ctx: InvocationContext) -> AsyncGenerator[Event]:
        real = clone_specialist(materialize_specialist(self.name), self.parent_agent)
        real.parent_agent = self.parent_agent
        async for event in real.run_async(ctx):
            yield event


def _stub(adk_name: str, model: Any) -> BaseAgent:
    return LazySpecialistAgent(
        name=adk_name,
        description=_DESCRIPTIONS.get(adk_name, adk_name),
    )


def known_specialist_names() -> frozenset[str]:
    return frozenset(name for name, _, _ in _SPECIALIST_LOADERS)


def build_stub_sub_agents(model: Any) -> list[Any]:
    """Return specialist stubs (or already-materialized agents) for the catalog.

    Specialists whose services are not configured are left out, so the
    orchestrator cannot transfer to them (see ``src/config/agent_availability``).
    """
    agents: list[Any] = []
    for adk_name, _, _ in _SPECIALIST_LOADERS:
        if not is_agent_available(adk_name):
            continue
        raw = dict.__getitem__(_registry, adk_name)
        if isinstance(raw, _PendingAgent):
            agents.append(_stub(adk_name, model))
        else:
            agents.append(raw)
    return agents


def materialize_specialist(adk_name: str) -> Any:
    """Import and cache the real specialist; raise if unknown."""
    if adk_name not in _registry:
        raise KeyError(adk_name)
    agent = _registry[adk_name]
    if agent.name != adk_name:
        raise ValueError(
            f"Specialist {adk_name!r} loaded an agent named {agent.name!r}"
        )
    return agent


def agent_sub_agents(agent: Any) -> list[Any]:
    """Use ADK 2's public catalog, retaining compatibility with legacy objects."""
    public = getattr(agent, "sub_agents", None)
    return public if isinstance(public, list) else getattr(agent, "_sub_agents", [])


def set_agent_sub_agents(agent: Any, children: list[Any]) -> None:
    """Replace the catalog that ADK actually uses for agent lookup."""
    if isinstance(getattr(agent, "sub_agents", None), list):
        agent.sub_agents = children
    else:
        agent._sub_agents = children
    for child in children:
        if hasattr(child, "parent_agent"):
            child.parent_agent = agent


def clone_specialist(agent: Any, parent: Any) -> Any:
    """Clone a blueprint with handback instructions for its actual parent."""
    updates = {}
    original_parent = getattr(agent, "parent_agent", None)
    if original_parent is not None:
        for field in ("instruction", "static_instruction"):
            text = getattr(agent, field, None)
            if isinstance(text, str):
                updates[field] = text.replace(
                    HANDBACK_PROMPT_TEMPLATE.format(parent_name=original_parent.name),
                    HANDBACK_PROMPT_TEMPLATE.format(parent_name=parent.name),
                )
    return agent.clone(update=updates)


def replace_stub_with_real(parent: Any, adk_name: str, canonical: list[Any]) -> Any:
    """Swap a stub in *parent* and *canonical* for the materialized specialist."""
    real = materialize_specialist(adk_name)
    # A registry entry is a blueprint. Each run owns its own agent tree and
    # parent links; mutating the shared blueprint races concurrent requests.
    if isinstance(parent, Agent):
        real = clone_specialist(real, parent)
        catalogs = (agent_sub_agents(parent),)
    else:
        catalogs = (canonical, agent_sub_agents(parent))
    for lst in catalogs:
        if not lst:
            continue
        for i, sub in enumerate(lst):
            if getattr(sub, "name", None) == adk_name:
                lst[i] = real
                break
        else:
            lst.append(real)
    if hasattr(real, "parent_agent"):
        real.parent_agent = parent
    logger.info("orchestrator_specialist_materialized", agent_name=adk_name)
    return real


def clone_orchestrator(root: Any, canonical: list[Any], instruction: str) -> Any:
    """Shallow-copy the orchestrator so per-user catalog filters do not race."""
    if isinstance(root, Agent):
        clone = root.clone(update={"sub_agents": [], "instruction": instruction})
        set_agent_sub_agents(
            clone, [clone_specialist(agent, clone) for agent in canonical]
        )
        return clone
    try:
        clone = root.model_copy(deep=False)
    except Exception:  # noqa: BLE001
        import copy

        clone = copy.copy(root)
    clone._sub_agents = list(canonical)
    if hasattr(clone, "_instruction"):
        clone._instruction = instruction
    # Some ADK clones expose instruction as a read-only property. The private
    # field and config copies above and below still carry the per-run text.
    try:
        clone.instruction = instruction
    except Exception as exc:  # noqa: BLE001
        logger.debug(
            "orchestrator_clone_instruction_unset",
            error_type=type(exc).__name__,
        )
    if hasattr(clone, "_config") and hasattr(clone._config, "instruction"):
        clone._config.instruction = instruction
    return clone
