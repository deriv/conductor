"""Detect Playwright geolocation options that break TestMu Automate.

TestMu rejects ``newContext`` when the Playwright project/fixture still
sets ``geolocation`` / ``permissions: ['geolocation']`` (or calls
``setGeolocation`` / ``grantPermissions(['geolocation'])``).
"""

from __future__ import annotations

import os
import re
from typing import Any

from src.logging import get_logger
from src.tools.executor_client import call_executor_file_op
from src.utils.session_workspace import current_session_name

logger = get_logger(__name__)

_GEO_PATTERN = re.compile(
    r"geolocation\s*:|"
    r"setGeolocation\s*\(|"
    r"grantPermissions\s*\([^)]*['\"]geolocation['\"]|"
    r"permissions\s*:\s*\[[^\]]*['\"]geolocation['\"]",
    re.IGNORECASE | re.DOTALL,
)

_KNOWN_RELATIVE_PATHS = (
    "playwright.config.ts",
    "playwright.config.js",
    "playwright.config.mjs",
    "playwright.bs.config.ts",
    "playwright/fixtures.ts",
    "playwright/fixtures/index.ts",
    "playwright/fixtures/index.js",
)


def content_has_playwright_geolocation(content: str) -> bool:
    """Return True when *content* still configures Playwright geolocation."""
    return bool(content and _GEO_PATTERN.search(content))


def find_playwright_geo_hits(
    clone_root: str,
    *,
    file_cache: dict[str, Any] | None = None,
    max_search_reads: int = 40,
) -> list[str]:
    """Return relative/absolute paths under *clone_root* that still set geo.

    Checks known config/fixture paths plus a bounded filename search. Also
    inspects discovery ``_ctx_file_cache`` entries whose paths live under the
    clone. Returns an empty list when the executor/session cannot be queried
    (caller should treat that as "unknown", not as a hard fail).
    """
    if not clone_root:
        return []

    hits: list[str] = []
    seen: set[str] = set()

    def _note(path: str) -> None:
        if path and path not in seen:
            seen.add(path)
            hits.append(path)

    if isinstance(file_cache, dict):
        root_norm = os.path.normpath(clone_root)
        for cache_key, result in file_cache.items():
            path = str(cache_key).split(":", 1)[0]
            path_norm = os.path.normpath(path) if path else ""
            if not path_norm or (
                path_norm != root_norm and not path_norm.startswith(root_norm + os.sep)
            ):
                continue
            content = ""
            if isinstance(result, dict):
                content = str(result.get("content") or "")
            elif isinstance(result, str):
                content = result
            if content_has_playwright_geolocation(content):
                _note(path)

    session_name = current_session_name()
    if not session_name:
        return hits

    candidates: list[str] = [
        os.path.join(clone_root, rel) for rel in _KNOWN_RELATIVE_PATHS
    ]

    for directory in (clone_root, os.path.join(clone_root, "playwright")):
        try:
            matches = call_executor_file_op(
                "search",
                {
                    "session_name": session_name,
                    "directory": directory,
                    "regex_pattern": r".*(fixture|config).*\.(ts|js|mjs)$",
                },
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug(
                "playwright_geo_search_failed", error=str(exc), directory=directory
            )
            continue
        if not isinstance(matches, list):
            continue
        for entry in matches:
            if not isinstance(entry, dict) or entry.get("error"):
                continue
            path = entry.get("path")
            if isinstance(path, str):
                candidates.append(path)

    reads = 0
    for path in candidates:
        if path in seen or reads >= max_search_reads:
            continue
        try:
            result = call_executor_file_op(
                "read", {"session_name": session_name, "path": path}
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug("playwright_geo_read_failed", error=str(exc), path=path)
            continue
        reads += 1
        if not isinstance(result, dict):
            continue
        if result.get("error"):
            continue
        content = str(result.get("content") or "")
        if content_has_playwright_geolocation(content):
            _note(path)

    return hits
