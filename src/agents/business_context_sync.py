"""Background sync for the org's business-context store.

Mirrors ``src.agents.org_skills_sync``'s poll + cache pattern: a curated set
of "always read" roots (``settings.SPEC_AGENT_BUSINESS_CONTEXT_SYNC_PATHS`` —
the constitution, the repo map, the figure-register README) is
fetched from ``your-org/business-facts-directory`` on a daemon thread and written to
a writable cache directory (``spec_agent.tools.business_context_tool.get_cache_dir()``
— an unpredictable, owner-only-permission directory created via
``tempfile.mkdtemp()``, not a fixed well-known path). A directory root (e.g.
``"facts/openspec/specs"``) is expanded recursively via
``business_context_tool.list_directory_files`` into concrete file paths, so
new docs added under it are picked up without a settings change.
``fetch_business_context`` prefers that cache over a live GitHub call, so the
Planner/Coder can read the constitution and figure register even when GitHub
App credentials aren't available at call time, and without spending a
request on every turn.

Individual path failures are logged and skipped so one bad/renamed path does
not abort the rest of the sync — except a GitHub 429 (rate limited), which
aborts the rest of the cycle instead of retrying every remaining curated path
straight into the same rate limit.
"""

from __future__ import annotations

import atexit
import os
import tempfile
import threading
from pathlib import Path

from spec_agent.tools import business_context_tool
from src.callbacks.background_sync import BackgroundSyncListener
from src.config.settings import settings
from src.logging import get_logger

logger = get_logger(__name__)

_listener: BackgroundSyncListener | None = None
_listener_lock = threading.Lock()
_atexit_registered = False


def _mkdir_private(path: Path) -> None:
    """Create *path* and any missing parent directories, each restricted to
    owner-only ``0700``.

    ``Path.mkdir(parents=True, mode=0o700)`` only applies *mode* to the leaf
    directory it creates — every missing intermediate parent is created with
    the platform default (typically ``0755``), silently breaking the
    cache directory's owner-only isolation for any nested sync path (e.g.
    ``context/products.md``).
    """
    missing: list[Path] = []
    current = path
    while not current.exists():
        missing.append(current)
        current = current.parent
    for directory in reversed(missing):
        directory.mkdir(mode=0o700)


def _atomic_write_text(path: Path, content: str) -> None:
    """Write ``content`` to ``path`` via temp file + ``os.replace`` (same dir)."""
    _mkdir_private(path.parent)
    fd, tmp_name = tempfile.mkstemp(
        dir=path.parent,
        prefix=f".{path.name}.",
        suffix=".tmp",
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as tmp:
            tmp.write(content)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _expand_sync_roots() -> tuple[list[str], dict[str, str]]:
    """Resolve each configured root (file or directory) into concrete file paths.

    A listing failure for one root (e.g. renamed/missing) is logged and
    skipped rather than aborting expansion of the other roots. Order is
    preserved and duplicates (e.g. two roots overlapping) are dropped.

    Also returns a content cache: a root that's a plain file (e.g.
    ``"constitution.md"``) has its full body fetched by
    ``list_directory_files`` just to learn it isn't a directory — the second
    return value lets the caller reuse that content instead of immediately
    re-fetching the exact same file via ``fetch_file_for_cache``. A root
    expanded from a directory listing has no entry here (its files were only
    ever named, not fetched, during expansion).
    """
    file_paths: list[str] = []
    seen: set[str] = set()
    content_cache: dict[str, str] = {}
    for raw_path in settings.SPEC_AGENT_BUSINESS_CONTEXT_SYNC_PATHS:
        try:
            normalized = business_context_tool.normalize_repo_path(raw_path)
            if not normalized:
                continue
            expanded = business_context_tool.list_directory_files(
                normalized, _content_cache=content_cache
            )
        except business_context_tool.BusinessContextRateLimitedError as exc:
            # Every remaining root's listing call would hit the same rate
            # limit — stop expanding instead of retrying straight into it,
            # mirroring sync_business_context's fetch-phase short-circuit.
            logger.warning(
                "business_context_sync_listing_rate_limited_aborting_expansion",
                path=raw_path,
                error=str(exc),
            )
            break
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "business_context_sync_listing_failed",
                path=raw_path,
                error=str(exc),
            )
            continue
        for file_path in expanded:
            if file_path not in seen:
                seen.add(file_path)
                file_paths.append(file_path)
    return file_paths, content_cache


def sync_business_context() -> list[str]:
    """Warm the local cache for the curated business-context docs.

    Returns the list of repo-relative paths successfully synced.
    """
    if not settings.SPEC_AGENT_BUSINESS_CONTEXT_SYNC_ENABLED:
        logger.info("business_context_sync_disabled")
        return []

    synced: list[str] = []
    file_paths, content_cache = _expand_sync_roots()
    for normalized in file_paths:
        try:
            cached_content = content_cache.get(normalized)
            content = (
                cached_content
                if cached_content
                else business_context_tool.fetch_file_for_cache(normalized)
            )
            _atomic_write_text(
                business_context_tool.get_cache_dir() / normalized,
                content,
            )
        except business_context_tool.BusinessContextRateLimitedError as exc:
            # Every remaining file would hit the same rate limit — stop this
            # cycle instead of retrying straight into it again.
            logger.warning(
                "business_context_sync_rate_limited_aborting_cycle",
                path=normalized,
                error=str(exc),
            )
            break
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "business_context_sync_path_failed",
                path=normalized,
                error=str(exc),
            )
            continue
        synced.append(normalized)
        logger.info("business_context_synced", path=normalized)
    return synced


def start_business_context_background_sync() -> BackgroundSyncListener | None:
    """Start the daemon syncer (idempotent). Returns the listener or None if disabled."""
    if not settings.SPEC_AGENT_BUSINESS_CONTEXT_SYNC_ENABLED:
        logger.info("business_context_background_sync_not_started_disabled")
        return None

    global _listener, _atexit_registered  # noqa: PLW0603
    with _listener_lock:
        if _listener is not None:
            return _listener
        configured_interval = int(
            settings.SPEC_AGENT_BUSINESS_CONTEXT_SYNC_INTERVAL_SECONDS
        )
        interval = max(60, configured_interval)
        if interval != configured_interval:
            logger.warning(
                "business_context_sync_interval_floored",
                configured_seconds=configured_interval,
                floor_seconds=interval,
            )
        _listener = BackgroundSyncListener(
            sync_fn=sync_business_context,
            interval_seconds=interval,
            thread_name="business-context-sync",
        )
        _listener.start()
        # Register the idempotent module-level stop() once, not the listener's
        # bound .stop method each cycle — a stop()/start() restart (e.g. in
        # tests) would otherwise accumulate stale atexit handlers each still
        # holding a reference to its own (by-then-replaced) listener object.
        if not _atexit_registered:
            atexit.register(stop_business_context_background_sync)
            _atexit_registered = True
        if settings.SPEC_AGENT_BUSINESS_CONTEXT_SYNC_ON_STARTUP:
            # Non-blocking: wakes the poll thread; sync runs off the main thread.
            _listener.notify_activity()
        logger.info(
            "business_context_background_sync_started",
            interval_seconds=interval,
            on_startup=settings.SPEC_AGENT_BUSINESS_CONTEXT_SYNC_ON_STARTUP,
        )
        return _listener


def stop_business_context_background_sync() -> None:
    """Stop the daemon syncer if running."""
    global _listener  # noqa: PLW0603
    with _listener_lock:
        if _listener is not None:
            _listener.stop()
            _listener = None
