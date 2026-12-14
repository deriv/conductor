"""Lazy agent registry — defers heavy agent imports/builds until first access.

Why this exists
---------------
``adk_server.py`` historically built two full agent registries at startup:
~17 cron agents (``_build_cron_agent_registry``) and ~10 CI-lean agent
builders (``overlay_unattended_spec_agents``). Importing those modules pulls
in the ADK runtime, LiteLLM, MCP clients, and provider SDKs — the dominant
fixed cost of the conductor-server pod's RSS plateau, retained 24/7 even though
most agents fire for only a few minutes per day.

``LazyAgentRegistry`` behaves like a ``dict[str, Agent]`` for readers
(``get`` / ``__getitem__`` / ``keys`` / ``__contains__`` / iteration) but
stores a loader per agent_id and materializes the agent on first access,
caching the result in place so subsequent accesses are plain dict hits.

Failure semantics mirror the previous eager behavior:

- ``fail_loud=False`` (cron import-attr loaders): on failure the entry is
  dropped from the registry and ``get`` returns ``None`` — the same net
  outcome as the old startup-time skip ("this agent will be unavailable for
  scheduled jobs"), except the error now surfaces at first job fire instead
  of at server startup.
- ``fail_loud=True`` (CI-lean builder loaders): the original exception is
  re-raised so the calling job fails fast and loudly, preserving the
  fail-loud contract for unattended CI agents.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from src.logging import get_logger

logger = get_logger(__name__)


class _PendingAgent:
    """Registry placeholder holding the loader for an agent not yet built."""

    __slots__ = ("agent_id", "loader", "fail_loud")

    def __init__(
        self, agent_id: str, loader: Callable[[], Any], fail_loud: bool
    ) -> None:
        self.agent_id = agent_id
        self.loader = loader
        self.fail_loud = fail_loud


class LazyAgentRegistry(dict[str, Any]):
    """dict[agent_id -> agent] that imports/builds each agent on first access."""

    def register(
        self, agent_id: str, loader: Callable[[], Any], *, fail_loud: bool
    ) -> None:
        """Register *loader* to be called on first access of *agent_id*."""
        dict.__setitem__(self, agent_id, _PendingAgent(agent_id, loader, fail_loud))

    def _materialize(self, agent_id: str) -> Any:
        pending = dict.__getitem__(self, agent_id)
        if not isinstance(pending, _PendingAgent):
            return pending
        try:
            agent = pending.loader()
        except Exception as exc:
            if pending.fail_loud:
                raise
            # Drop the entry so the agent is absent from the registry —
            # identical to the old eager behaviour of skipping agents whose
            # import failed. The exception is chained into the log record so
            # the traceback stays debuggable.
            dict.__delitem__(self, agent_id)
            logger.error(
                "lazy_agent_registry_load_failed",
                agent_id=agent_id,
                error=str(exc),
                exc_info=True,
            )
            return None
        dict.__setitem__(self, agent_id, agent)
        logger.info("lazy_agent_registry_loaded", agent_id=agent_id)
        return agent

    def __getitem__(self, agent_id: str) -> Any:
        return self._materialize(agent_id)

    def get(self, agent_id: str, default: Any = None) -> Any:
        if agent_id not in self:
            return default
        value = self._materialize(agent_id)
        return default if value is None else value
