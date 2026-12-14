"""Tests for business-context background sync (cache warming)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from spec_agent.tools import business_context_tool
from src.agents import business_context_sync as bcs
from src.config.settings import settings


@pytest.fixture(autouse=True)
def _isolated_cache_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(business_context_tool, "get_cache_dir", lambda: tmp_path)


def _identity_list_directory_files(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stub list_directory_files as a passthrough (path resolves to itself).

    Used by tests that only care about the fetch phase, not expansion.
    """
    monkeypatch.setattr(
        business_context_tool, "list_directory_files", lambda path, **_kw: [path]
    )


def test_sync_business_context_skips_when_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "SPEC_AGENT_BUSINESS_CONTEXT_SYNC_ENABLED", False)
    fetch_mock = MagicMock()
    monkeypatch.setattr(business_context_tool, "fetch_file_for_cache", fetch_mock)

    synced = bcs.sync_business_context()

    assert synced == []
    fetch_mock.assert_not_called()


def test_sync_business_context_writes_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "SPEC_AGENT_BUSINESS_CONTEXT_SYNC_ENABLED", True)
    monkeypatch.setattr(
        settings,
        "SPEC_AGENT_BUSINESS_CONTEXT_SYNC_PATHS",
        ["constitution.md", "context/vision.md"],
    )
    _identity_list_directory_files(monkeypatch)
    contents = {
        "constitution.md": "# The constitution",
        "context/vision.md": "# Vision",
    }
    monkeypatch.setattr(
        business_context_tool,
        "fetch_file_for_cache",
        lambda path: contents[path],
    )

    synced = bcs.sync_business_context()

    assert set(synced) == {"constitution.md", "context/vision.md"}
    assert (tmp_path / "constitution.md").read_text(encoding="utf-8") == (
        "# The constitution"
    )
    assert (tmp_path / "context" / "vision.md").read_text(encoding="utf-8") == (
        "# Vision"
    )
    context_mode = (tmp_path / "context").stat().st_mode & 0o777
    assert context_mode == 0o700, (
        f"nested cache subdirectory must stay owner-only, got {oct(context_mode)}"
    )


def test_sync_business_context_reuses_content_from_listing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A plain-file root's content is fetched once (by list_directory_files,
    to learn it isn't a directory) and reused for the cache write —
    fetch_file_for_cache must not be called again for the same path.
    """
    monkeypatch.setattr(settings, "SPEC_AGENT_BUSINESS_CONTEXT_SYNC_ENABLED", True)
    monkeypatch.setattr(
        settings, "SPEC_AGENT_BUSINESS_CONTEXT_SYNC_PATHS", ["constitution.md"]
    )

    def _list(path: str, _content_cache: dict | None = None, **_kw) -> list[str]:
        if _content_cache is not None:
            _content_cache[path] = "# The constitution"
        return [path]

    monkeypatch.setattr(business_context_tool, "list_directory_files", _list)
    fetch_mock = MagicMock(side_effect=AssertionError("should reuse listing content"))
    monkeypatch.setattr(business_context_tool, "fetch_file_for_cache", fetch_mock)

    synced = bcs.sync_business_context()

    assert synced == ["constitution.md"]
    assert (tmp_path / "constitution.md").read_text(encoding="utf-8") == (
        "# The constitution"
    )
    fetch_mock.assert_not_called()


def test_atomic_write_text_creates_nested_dirs_owner_only(
    tmp_path: Path,
) -> None:
    """Every directory level created under the cache root — not just the
    leaf — must be 0700; ``Path.mkdir(parents=True, mode=...)`` only applies
    *mode* to the leaf, silently leaving intermediates world-readable.
    """
    target = tmp_path / "a" / "b" / "c.md"

    bcs._atomic_write_text(target, "content")

    assert target.read_text(encoding="utf-8") == "content"
    for directory in (tmp_path / "a", tmp_path / "a" / "b"):
        mode = directory.stat().st_mode & 0o777
        assert mode == 0o700, f"{directory} must be owner-only, got {oct(mode)}"


def test_sync_business_context_skips_failed_path_and_continues(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "SPEC_AGENT_BUSINESS_CONTEXT_SYNC_ENABLED", True)
    monkeypatch.setattr(
        settings,
        "SPEC_AGENT_BUSINESS_CONTEXT_SYNC_PATHS",
        ["missing.md", "constitution.md"],
    )
    _identity_list_directory_files(monkeypatch)

    def _fetch(path: str) -> str:
        if path == "missing.md":
            raise ValueError("404 Not Found")
        return "# The constitution"

    monkeypatch.setattr(business_context_tool, "fetch_file_for_cache", _fetch)

    synced = bcs.sync_business_context()

    assert synced == ["constitution.md"]
    assert (tmp_path / "constitution.md").is_file()
    assert not (tmp_path / "missing.md").exists()


def test_sync_business_context_rejects_traversal_path_and_continues(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A misconfigured curated path with a `..` segment is skipped, not fatal."""
    monkeypatch.setattr(settings, "SPEC_AGENT_BUSINESS_CONTEXT_SYNC_ENABLED", True)
    monkeypatch.setattr(
        settings,
        "SPEC_AGENT_BUSINESS_CONTEXT_SYNC_PATHS",
        ["../escape.md", "constitution.md"],
    )
    _identity_list_directory_files(monkeypatch)
    monkeypatch.setattr(
        business_context_tool,
        "fetch_file_for_cache",
        lambda path: "# The constitution",
    )

    synced = bcs.sync_business_context()

    assert synced == ["constitution.md"]


def test_sync_business_context_aborts_cycle_on_rate_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A 429 on one path stops the rest of the cycle instead of retrying
    every remaining curated path straight into the same rate limit.
    """
    monkeypatch.setattr(settings, "SPEC_AGENT_BUSINESS_CONTEXT_SYNC_ENABLED", True)
    monkeypatch.setattr(
        settings,
        "SPEC_AGENT_BUSINESS_CONTEXT_SYNC_PATHS",
        ["constitution.md", "context/vision.md", "context/products.md"],
    )
    _identity_list_directory_files(monkeypatch)

    def _fetch(path: str) -> str:
        if path == "constitution.md":
            return "# The constitution"
        raise business_context_tool.BusinessContextRateLimitedError(
            f"business-context request failed for path {path!r}: 429 Too Many Requests"
        )

    monkeypatch.setattr(business_context_tool, "fetch_file_for_cache", _fetch)

    synced = bcs.sync_business_context()

    assert synced == ["constitution.md"]
    assert (tmp_path / "constitution.md").is_file()
    assert not (tmp_path / "context" / "products.md").exists()


def test_sync_business_context_expands_a_directory_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A directory root (e.g. "context") is expanded into its concrete files
    at sync time — new docs added under it don't need a settings change.
    """
    monkeypatch.setattr(settings, "SPEC_AGENT_BUSINESS_CONTEXT_SYNC_ENABLED", True)
    monkeypatch.setattr(settings, "SPEC_AGENT_BUSINESS_CONTEXT_SYNC_PATHS", ["context"])
    monkeypatch.setattr(
        business_context_tool,
        "list_directory_files",
        lambda path, **_kw: ["context/vision.md", "context/products.md"]
        if path == "context"
        else [path],
    )
    contents = {
        "context/vision.md": "# Vision",
        "context/products.md": "# Products",
    }
    monkeypatch.setattr(
        business_context_tool, "fetch_file_for_cache", lambda path: contents[path]
    )

    synced = bcs.sync_business_context()

    assert set(synced) == {"context/vision.md", "context/products.md"}
    assert (tmp_path / "context" / "vision.md").read_text(encoding="utf-8") == (
        "# Vision"
    )
    assert (tmp_path / "context" / "products.md").read_text(encoding="utf-8") == (
        "# Products"
    )


def test_sync_business_context_skips_failed_listing_and_continues(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A listing failure for one root (e.g. renamed/missing directory)
    doesn't prevent the other configured roots from syncing.
    """
    monkeypatch.setattr(settings, "SPEC_AGENT_BUSINESS_CONTEXT_SYNC_ENABLED", True)
    monkeypatch.setattr(
        settings,
        "SPEC_AGENT_BUSINESS_CONTEXT_SYNC_PATHS",
        ["missing-dir", "constitution.md"],
    )

    def _list(path: str, **_kw) -> list[str]:
        if path == "missing-dir":
            raise ValueError("404 Not Found")
        return [path]

    monkeypatch.setattr(business_context_tool, "list_directory_files", _list)
    monkeypatch.setattr(
        business_context_tool,
        "fetch_file_for_cache",
        lambda path: "# The constitution",
    )

    synced = bcs.sync_business_context()

    assert synced == ["constitution.md"]


def test_sync_business_context_aborts_expansion_on_listing_rate_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A 429 during directory-listing expansion stops expanding the rest of
    the curated roots instead of retrying each one straight into the same
    rate limit — mirrors the short-circuit already applied to the fetch
    phase in ``sync_business_context``.
    """
    monkeypatch.setattr(settings, "SPEC_AGENT_BUSINESS_CONTEXT_SYNC_ENABLED", True)
    monkeypatch.setattr(
        settings,
        "SPEC_AGENT_BUSINESS_CONTEXT_SYNC_PATHS",
        ["context", "openspec/specs", "constitution.md"],
    )

    def _list(path: str, **_kw) -> list[str]:
        if path == "context":
            return ["context/vision.md"]
        raise business_context_tool.BusinessContextRateLimitedError(
            f"business-context request failed for path {path!r}: 429 Too Many Requests"
        )

    monkeypatch.setattr(business_context_tool, "list_directory_files", _list)
    monkeypatch.setattr(
        business_context_tool,
        "fetch_file_for_cache",
        lambda path: "content",
    )

    synced = bcs.sync_business_context()

    assert synced == ["context/vision.md"]


def test_start_business_context_background_sync_is_non_blocking(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "SPEC_AGENT_BUSINESS_CONTEXT_SYNC_ENABLED", True)
    monkeypatch.setattr(
        settings, "SPEC_AGENT_BUSINESS_CONTEXT_SYNC_INTERVAL_SECONDS", 3600
    )
    monkeypatch.setattr(settings, "SPEC_AGENT_BUSINESS_CONTEXT_SYNC_ON_STARTUP", True)

    started = MagicMock()
    notified = MagicMock()

    class FakeListener:
        def __init__(self, sync_fn, interval_seconds, thread_name):  # noqa: ANN001
            self.sync_fn = sync_fn
            self.interval_seconds = interval_seconds
            self.thread_name = thread_name

        def start(self) -> None:
            started()

        def notify_activity(self) -> None:
            notified()

        def stop(self) -> None:
            return None

    monkeypatch.setattr(bcs, "BackgroundSyncListener", FakeListener)
    monkeypatch.setattr(bcs, "_listener", None)

    listener = bcs.start_business_context_background_sync()
    assert listener is not None
    started.assert_called_once()
    notified.assert_called_once()
    assert listener.interval_seconds == 3600

    bcs.stop_business_context_background_sync()


def test_start_business_context_background_sync_warns_when_interval_floored(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A configured interval below the 60s floor is still honored (clamped),
    but must log a warning so an operator can see their setting was
    overridden rather than silently getting a different cadence.
    """
    monkeypatch.setattr(settings, "SPEC_AGENT_BUSINESS_CONTEXT_SYNC_ENABLED", True)
    monkeypatch.setattr(
        settings, "SPEC_AGENT_BUSINESS_CONTEXT_SYNC_INTERVAL_SECONDS", 5
    )
    monkeypatch.setattr(settings, "SPEC_AGENT_BUSINESS_CONTEXT_SYNC_ON_STARTUP", False)

    class FakeListener:
        def __init__(self, sync_fn, interval_seconds, thread_name):  # noqa: ANN001
            self.interval_seconds = interval_seconds

        def start(self) -> None:
            return None

        def notify_activity(self) -> None:
            return None

        def stop(self) -> None:
            return None

    warning_mock = MagicMock()
    monkeypatch.setattr(bcs, "BackgroundSyncListener", FakeListener)
    monkeypatch.setattr(bcs.logger, "warning", warning_mock)
    monkeypatch.setattr(bcs, "_listener", None)

    listener = bcs.start_business_context_background_sync()
    assert listener is not None
    assert listener.interval_seconds == 60
    warning_mock.assert_any_call(
        "business_context_sync_interval_floored",
        configured_seconds=5,
        floor_seconds=60,
    )

    bcs.stop_business_context_background_sync()


def test_start_business_context_background_sync_returns_none_when_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "SPEC_AGENT_BUSINESS_CONTEXT_SYNC_ENABLED", False)
    monkeypatch.setattr(bcs, "_listener", None)

    assert bcs.start_business_context_background_sync() is None


def test_start_business_context_background_sync_is_idempotent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "SPEC_AGENT_BUSINESS_CONTEXT_SYNC_ENABLED", True)
    monkeypatch.setattr(settings, "SPEC_AGENT_BUSINESS_CONTEXT_SYNC_ON_STARTUP", False)

    started = MagicMock()

    class FakeListener:
        def __init__(self, sync_fn, interval_seconds, thread_name):  # noqa: ANN001
            pass

        def start(self) -> None:
            started()

        def notify_activity(self) -> None:
            pass

        def stop(self) -> None:
            return None

    monkeypatch.setattr(bcs, "BackgroundSyncListener", FakeListener)
    monkeypatch.setattr(bcs, "_listener", None)

    first = bcs.start_business_context_background_sync()
    second = bcs.start_business_context_background_sync()

    assert first is second
    started.assert_called_once()

    bcs.stop_business_context_background_sync()


def test_start_business_context_background_sync_registers_atexit_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A stop()/start() restart cycle must not accumulate atexit handlers —
    each stale handler would hold a reference to its own, by-then-replaced
    listener object and could double-stop it at process exit.
    """
    monkeypatch.setattr(settings, "SPEC_AGENT_BUSINESS_CONTEXT_SYNC_ENABLED", True)
    monkeypatch.setattr(settings, "SPEC_AGENT_BUSINESS_CONTEXT_SYNC_ON_STARTUP", False)
    monkeypatch.setattr(bcs, "_listener", None)
    monkeypatch.setattr(bcs, "_atexit_registered", False)

    class FakeListener:
        def __init__(self, sync_fn, interval_seconds, thread_name):  # noqa: ANN001
            pass

        def start(self) -> None:
            pass

        def notify_activity(self) -> None:
            pass

        def stop(self) -> None:
            pass

    monkeypatch.setattr(bcs, "BackgroundSyncListener", FakeListener)
    register_mock = MagicMock()
    monkeypatch.setattr(bcs.atexit, "register", register_mock)

    bcs.start_business_context_background_sync()
    bcs.stop_business_context_background_sync()
    bcs.start_business_context_background_sync()

    register_mock.assert_called_once_with(bcs.stop_business_context_background_sync)

    bcs.stop_business_context_background_sync()
