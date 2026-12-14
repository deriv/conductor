"""Read-only catalog search over registered agent capabilities.

Specialists that cannot handle a request call this tool for a routing hint,
then hand control back to their parent orchestrator. It never executes another
agent or tool: results are metadata from ``AGENT_REGISTRY`` only.
"""

from __future__ import annotations

import re
from typing import Any

from src.config.agent_registry import AGENT_REGISTRY, AgentInfo
from src.config.settings import settings
from src.tools.authz import require_access

_TOKEN_RE = re.compile(r"[a-z0-9]+")

_HAND_BACK_INSTRUCTION = (
    "These matches are routing hints only. Do not invoke another agent's tools. "
    "Briefly name the best matching specialist, then call transfer_to_agent to "
    "return control to your parent orchestrator. The orchestrator applies "
    "authorization, confirmation, and delegation."
)
_NO_MATCH_INSTRUCTION = (
    "No authorized specialist matched this request. Transfer control to your "
    "parent orchestrator without inventing a target."
)


def get_allowed_agents_for_search() -> list[str] | str | None:
    """Return the request-scoped ``allowed_agents`` list, ``"all"``, or None."""
    try:
        from slack_orchestrator.callbacks.authorization_callback import (
            get_allowed_agents_from_context,
        )
    except ImportError:
        return None
    return get_allowed_agents_from_context()


def _clamp_max_results(raw: object) -> int:
    default = settings.AGENT_CAPABILITY_SEARCH_DEFAULT_MAX_RESULTS
    cap = settings.AGENT_CAPABILITY_SEARCH_HARD_CAP_MAX_RESULTS
    try:
        n = int(raw) if raw is not None else default
    except (TypeError, ValueError):
        n = default
    return max(1, min(n, cap))


def _tokens(query: str) -> list[str]:
    min_len = settings.AGENT_CAPABILITY_SEARCH_MIN_TOKEN_LEN
    return [t for t in _TOKEN_RE.findall(query.lower()) if len(t) >= min_len]


def _field_has_token(field: str, token: str) -> bool:
    if len(token) <= settings.AGENT_CAPABILITY_SEARCH_MIN_TOKEN_LEN:
        return bool(re.search(rf"\b{re.escape(token)}\b", field))
    return token in field


def _searchable_agents(
    allowed_agents: list[str] | str | None,
    agents: tuple[AgentInfo, ...] | None = None,
) -> tuple[AgentInfo, ...]:
    catalog = agents if agents is not None else AGENT_REGISTRY
    public = tuple(agent for agent in catalog if not agent.internal)
    if allowed_agents is None or allowed_agents == "all":
        return public
    if not isinstance(allowed_agents, list):
        return ()
    allowed = {name for name in allowed_agents if isinstance(name, str) and name}
    return tuple(agent for agent in public if agent.auth_name in allowed)


def _score_agent(agent: AgentInfo, tokens: list[str], query_norm: str) -> int:
    keywords = " ".join(agent.keywords).lower()
    capabilities = " ".join(agent.capabilities).lower()
    routing = agent.routing_hint.lower()
    description = agent.description.lower()
    names = f"{agent.agent_id} {agent.display_name} {agent.auth_name}".lower()
    score = 0
    for token in tokens:
        if _field_has_token(keywords, token):
            score += 10
        if _field_has_token(names, token):
            score += 6
        if _field_has_token(routing, token):
            score += 4
        if _field_has_token(capabilities, token):
            score += 4
        if _field_has_token(description, token):
            score += 2
    if query_norm and len(query_norm) >= settings.AGENT_CAPABILITY_SEARCH_MIN_TOKEN_LEN:
        haystack = f"{keywords} {routing} {capabilities} {description} {names}"
        if query_norm in haystack:
            score += 12
    return score


def match_agent_capabilities(
    query: str,
    *,
    max_results: int | None = None,
    allowed_agents: list[str] | str | None = "all",
    agents: tuple[AgentInfo, ...] | None = None,
) -> dict[str, Any]:
    """Rank authorized, non-internal registry entries for *query*.

    Pure matching helper used by the tool and by tests. Does not execute
    agents or tools.
    """
    if not isinstance(query, str):
        return {
            "query": "",
            "matches": [],
            "match_count": 0,
            "instruction": _NO_MATCH_INSTRUCTION,
            "error": "query must be a string",
        }
    stripped = query.strip()
    if not stripped:
        return {
            "query": "",
            "matches": [],
            "match_count": 0,
            "instruction": _NO_MATCH_INSTRUCTION,
            "error": "query must be a non-empty string",
        }
    if len(stripped) > settings.AGENT_CAPABILITY_SEARCH_MAX_QUERY_CHARS:
        return {
            "query": stripped[: settings.AGENT_CAPABILITY_SEARCH_MAX_QUERY_CHARS],
            "matches": [],
            "match_count": 0,
            "instruction": _NO_MATCH_INSTRUCTION,
            "error": (
                "query exceeds "
                f"{settings.AGENT_CAPABILITY_SEARCH_MAX_QUERY_CHARS} characters"
            ),
        }

    capped = _clamp_max_results(max_results)
    tokens = _tokens(stripped)
    query_norm = " ".join(stripped.lower().split())
    if not tokens:
        return {
            "query": stripped,
            "matches": [],
            "match_count": 0,
            "instruction": _NO_MATCH_INSTRUCTION,
        }

    scored: list[tuple[int, AgentInfo]] = []
    for agent in _searchable_agents(allowed_agents, agents):
        score = _score_agent(agent, tokens, query_norm)
        if score > 0:
            scored.append((score, agent))
    scored.sort(key=lambda item: (-item[0], item[1].agent_id))

    matches = [
        {
            "agent_id": agent.agent_id,
            "display_name": agent.display_name,
            "description": agent.description,
            "routing_hint": agent.routing_hint,
            "read_only": agent.read_only,
            "score": score,
        }
        for score, agent in scored[:capped]
    ]
    return {
        "query": stripped,
        "matches": matches,
        "match_count": len(matches),
        "instruction": _HAND_BACK_INSTRUCTION if matches else _NO_MATCH_INSTRUCTION,
    }


@require_access(level="read")
def search_agent_capabilities(
    query: str,
    max_results: int = settings.AGENT_CAPABILITY_SEARCH_DEFAULT_MAX_RESULTS,
) -> dict:
    """Search other specialists' declared capabilities when you cannot do the job.

    Call this once with a short description of the missing capability. Results
    are routing metadata only — names, descriptions, and a handback instruction.
    Do not treat a match as permission to invoke another agent's tools. After
    reading the result, transfer control to your parent orchestrator.

    Args:
        query: Short description of the job you cannot do (max 500 characters).
        max_results: Maximum matches to return (1-10, default 5).

    Returns:
        A dict with ``matches`` (authorized specialists), ``match_count``, and
        an ``instruction`` telling you how to hand back. Never executes tools.

    """
    return match_agent_capabilities(
        query,
        max_results=_clamp_max_results(max_results),
        allowed_agents=get_allowed_agents_for_search(),
    )
