"""Tests for shared ADK App / RunConfig helpers."""

from google.adk.agents.context_cache_config import ContextCacheConfig
from google.adk.apps import App
from google.adk.sessions.base_session_service import GetSessionConfig

from src.adk.runtime import (
    context_cache_config,
    default_run_config,
    session_load_config,
    wrap_app,
)
from src.config.settings import settings


def test_context_cache_config_matches_settings() -> None:
    """App-level cache knobs come from settings, not ADK defaults alone."""
    cfg = context_cache_config()
    assert isinstance(cfg, ContextCacheConfig)
    assert cfg.cache_intervals == settings.ADK_CONTEXT_CACHE_INTERVALS
    assert cfg.ttl_seconds == settings.ADK_CONTEXT_CACHE_TTL_SECONDS
    assert cfg.min_tokens == settings.ADK_CONTEXT_CACHE_MIN_TOKENS


def test_session_load_config_caps_recent_events() -> None:
    """get_session should only pull the configured tail of history."""
    cfg = session_load_config()
    assert isinstance(cfg, GetSessionConfig)
    assert cfg.num_recent_events == settings.ADK_SESSION_NUM_RECENT_EVENTS


def test_session_load_config_disabled_when_unset(monkeypatch) -> None:
    """None / 0 must not pass num_recent_events=0 (ADK would return no events)."""
    monkeypatch.setattr(settings, "ADK_SESSION_NUM_RECENT_EVENTS", None)
    assert session_load_config() is None
    monkeypatch.setattr(settings, "ADK_SESSION_NUM_RECENT_EVENTS", 0)
    assert session_load_config() is None


def test_default_run_config_includes_session_cap() -> None:
    """Every run should bound both LLM calls and loaded session events."""
    cfg = default_run_config(max_llm_calls=7)
    assert cfg.max_llm_calls == 7
    assert cfg.get_session_config is not None
    assert (
        cfg.get_session_config.num_recent_events
        == settings.ADK_SESSION_NUM_RECENT_EVENTS
    )


def test_wrap_app_attaches_context_cache(monkeypatch) -> None:
    """Runner(app=...) is how ADK 2.8 actually enables prompt cache."""
    from google.adk.agents import Agent

    monkeypatch.setattr(settings, "ADK_CONTEXT_CACHE_MIN_TOKENS", 2048)
    agent = Agent(name="cache_probe", instruction="hi")
    app = wrap_app(name="cache_probe_app", root_agent=agent, plugins=[])
    assert isinstance(app, App)
    assert app.context_cache_config is not None
    assert app.context_cache_config.min_tokens == 2048
