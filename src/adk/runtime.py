"""Shared ADK App / RunConfig so every entrypoint gets cache + history bounds."""

from __future__ import annotations

from typing import Any

from google.adk.agents.context_cache_config import ContextCacheConfig
from google.adk.agents.run_config import RunConfig
from google.adk.apps import App
from google.adk.sessions.base_session_service import GetSessionConfig

from src.config.settings import settings


def context_cache_config() -> ContextCacheConfig:
    """Anthropic/LiteLLM prompt cache for every LLM agent in an App."""
    return ContextCacheConfig(
        cache_intervals=settings.ADK_CONTEXT_CACHE_INTERVALS,
        ttl_seconds=settings.ADK_CONTEXT_CACHE_TTL_SECONDS,
        min_tokens=settings.ADK_CONTEXT_CACHE_MIN_TOKENS,
    )


def session_load_config() -> GetSessionConfig | None:
    """Cap events loaded from storage; summaries live in session.state.

    ADK treats num_recent_events=0 as "return no events"; treat 0/negative
    the same as None (load everything) rather than emptying history.
    """
    n = settings.ADK_SESSION_NUM_RECENT_EVENTS
    if n is None or n < 1:
        return None
    return GetSessionConfig(num_recent_events=n)


def default_run_config(*, max_llm_calls: int | None = None) -> RunConfig:
    """Production RunConfig: LLM-call cap plus bounded session history."""
    return RunConfig(
        max_llm_calls=(
            settings.ADK_MAX_LLM_CALLS if max_llm_calls is None else max_llm_calls
        ),
        get_session_config=session_load_config(),
    )


def wrap_app(
    *,
    name: str,
    root_agent: Any,
    plugins: list[Any] | None = None,
) -> App:
    """Build an ADK App with prompt cache enabled. Do not also pass plugins= to Runner.

    Uses ``model_construct`` like Runner's legacy ``(app_name, agent)`` path so
    tests can pass mock agents; ``context_cache_config`` is what production needs.
    """
    return App.model_construct(
        name=name,
        root_agent=root_agent,
        plugins=list(plugins or []),
        context_cache_config=context_cache_config(),
    )
