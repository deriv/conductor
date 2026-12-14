"""Tests for business_context_tool's real ``get_cache_dir()`` implementation.

Kept out of ``test_business_context_tool.py`` because that module's autouse
fixture stubs ``get_cache_dir`` to a fresh ``tmp_path`` for every other test
(to avoid sharing the process-wide memoized cache dir across tests) — these
tests need the *real* implementation instead.
"""

from __future__ import annotations

import stat
from unittest.mock import Mock

import pytest

from spec_agent.tools import business_context_tool


@pytest.fixture(autouse=True)
def _reset_memoized_cache_dir(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ensure each test observes a fresh lazy-init, not a prior test's directory."""
    monkeypatch.setattr(business_context_tool, "_cache_dir", None)
    monkeypatch.setattr(business_context_tool, "_cache_dir_cleanup_registered", False)


def test_get_cache_dir_creates_owner_only_directory() -> None:
    """The real cache dir is created via tempfile.mkdtemp() — owner-only
    permissions, not a fixed/predictable path under the shared system tempdir.
    """
    cache_dir = business_context_tool.get_cache_dir()

    assert cache_dir.is_dir()
    mode = stat.S_IMODE(cache_dir.stat().st_mode)
    assert mode == 0o700
    assert cache_dir.name != "conductor-business-context"  # not the old fixed name
    assert cache_dir.name.startswith("conductor-business-context-")


def test_get_cache_dir_is_memoized() -> None:
    """Repeated calls within the same process return the same directory."""
    first = business_context_tool.get_cache_dir()
    second = business_context_tool.get_cache_dir()

    assert first == second


def test_get_cache_dir_registers_cleanup_atexit_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """mkdtemp() never self-cleans; get_cache_dir() must register removal
    exactly once, not on every call.
    """
    register_mock = Mock()
    monkeypatch.setattr(business_context_tool.atexit, "register", register_mock)

    business_context_tool.get_cache_dir()
    business_context_tool.get_cache_dir()

    register_mock.assert_called_once_with(business_context_tool._cleanup_cache_dir)


def test_cleanup_cache_dir_removes_the_directory() -> None:
    """The registered atexit handler actually removes the directory."""
    cache_dir = business_context_tool.get_cache_dir()
    assert cache_dir.is_dir()

    business_context_tool._cleanup_cache_dir()

    assert not cache_dir.exists()


def test_cleanup_cache_dir_resets_globals_so_a_new_dir_is_created_and_registered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """After cleanup, get_cache_dir() must create *and register cleanup for*
    a fresh directory — not silently reuse a since-removed path with no
    cleanup registered for its replacement.
    """
    register_mock = Mock()
    monkeypatch.setattr(business_context_tool.atexit, "register", register_mock)

    first = business_context_tool.get_cache_dir()
    business_context_tool._cleanup_cache_dir()
    assert not first.exists()

    second = business_context_tool.get_cache_dir()

    assert second != first
    assert second.is_dir()
    assert register_mock.call_count == 2  # once per get_cache_dir() "session"


def test_cleanup_cache_dir_is_a_no_op_when_never_created() -> None:
    """Calling cleanup without ever creating a cache dir must not raise."""
    business_context_tool._cleanup_cache_dir()
