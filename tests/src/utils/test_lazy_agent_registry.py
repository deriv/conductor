"""Tests for the lazy agent registry (deferred cron/CI agent imports)."""

from unittest.mock import MagicMock

import pytest

from src.utils.lazy_agent_registry import LazyAgentRegistry


def test_loader_not_called_until_first_access() -> None:
    loader = MagicMock(return_value=object())
    registry = LazyAgentRegistry()
    registry.register("agent_a", loader, fail_loud=False)

    loader.assert_not_called()
    # Keys, membership, and iteration work before materialization.
    assert "agent_a" in registry
    assert sorted(registry.keys()) == ["agent_a"]


def test_get_materializes_and_caches() -> None:
    agent = object()
    loader = MagicMock(return_value=agent)
    registry = LazyAgentRegistry()
    registry.register("agent_a", loader, fail_loud=False)

    assert registry.get("agent_a") is agent
    assert registry.get("agent_a") is agent
    assert registry["agent_a"] is agent
    loader.assert_called_once_with()


def test_get_missing_key_returns_default() -> None:
    registry = LazyAgentRegistry()
    assert registry.get("nope") is None
    assert registry.get("nope", "fallback") == "fallback"


def test_getitem_missing_key_raises_keyerror() -> None:
    registry = LazyAgentRegistry()
    with pytest.raises(KeyError):
        registry["nope"]


def test_soft_failure_drops_entry_and_get_returns_none() -> None:
    loader = MagicMock(side_effect=ImportError("boom"))
    registry = LazyAgentRegistry()
    registry.register("agent_a", loader, fail_loud=False)

    assert registry.get("agent_a") is None
    # Same net effect as the old eager startup skip: the agent is absent.
    assert "agent_a" not in registry
    assert sorted(registry.keys()) == []
    loader.assert_called_once_with()


def test_fail_loud_reraises_and_entry_stays_pending() -> None:
    loader = MagicMock(side_effect=RuntimeError("build failed"))
    registry = LazyAgentRegistry()
    registry.register("agent_a", loader, fail_loud=True)

    with pytest.raises(RuntimeError, match="build failed"):
        registry.get("agent_a")
    # Entry is not dropped: the next access retries the loader.
    assert "agent_a" in registry
    with pytest.raises(RuntimeError, match="build failed"):
        registry["agent_a"]
    assert loader.call_count == 2


def test_copy_preserves_pending_loaders() -> None:
    agent = object()
    loader = MagicMock(return_value=agent)
    registry = LazyAgentRegistry()
    registry.register("agent_a", loader, fail_loud=False)
    registry["agent_b"] = object()

    copied = LazyAgentRegistry(registry)
    loader.assert_not_called()
    assert copied.get("agent_a") is agent
    loader.assert_called_once_with()
    assert "agent_b" in copied
