"""Bounded in-memory artifact service with LRU eviction and TTL.

``InMemoryArtifactService`` grows without bound, which creates a memory-leak
risk and retains session data (possibly PII) indefinitely.  This module wraps
it with:

* **Max-capacity eviction** — when the total number of stored artifact paths
  exceeds ``max_paths``, the oldest (LRU) paths are evicted first.
* **TTL-based expiry** — artifact paths older than ``ttl_seconds`` are lazily
  purged on the next ``save_artifact`` call.

The defaults are conservative and safe to deploy immediately.  Tune via the
``ARTIFACT_MAX_PATHS`` and ``ARTIFACT_TTL_SECONDS`` settings.
"""

from __future__ import annotations

import time
from collections import OrderedDict
from typing import Any

from google.adk.artifacts import InMemoryArtifactService
from google.genai import types
from pydantic import Field

from src.logging import get_logger

logger = get_logger(__name__)

_DEFAULT_MAX_PATHS = 5_000
_DEFAULT_TTL_SECONDS = 3 * 60 * 60  # 3 hours


class BoundedInMemoryArtifactService(InMemoryArtifactService):
    """``InMemoryArtifactService`` with LRU-capped, TTL-aware storage.

    All ``InMemoryArtifactService`` functionality is preserved; this class
    only overrides ``save_artifact`` to add eviction logic.
    """

    max_paths: int = Field(default=_DEFAULT_MAX_PATHS)
    ttl_seconds: int = Field(default=_DEFAULT_TTL_SECONDS)

    # LRU tracker: path -> insertion timestamp.  Pydantic v2 stores arbitrary
    # field types as long as they are not validated — we use ``model_config``
    # to allow arbitrary types.
    _lru: OrderedDict = None  # type: ignore[assignment]

    model_config = {"arbitrary_types_allowed": True}

    def model_post_init(self, __context: Any) -> None:
        super().model_post_init(__context)
        object.__setattr__(self, "_lru", OrderedDict())

    def _lru_access(self, path: str) -> None:
        """Record that *path* was just used (move to end = most-recently-used)."""
        lru: OrderedDict = object.__getattribute__(self, "_lru")
        if path in lru:
            lru.move_to_end(path)
        else:
            lru[path] = time.monotonic()

    def _evict_stale_and_overflow(self) -> None:
        """Remove TTL-expired paths and enforce the max-paths cap."""
        lru: OrderedDict = object.__getattribute__(self, "_lru")
        now = time.monotonic()

        # Expire TTL-old entries (scan from oldest end)
        ttl = self.ttl_seconds
        to_delete: list[str] = []
        for path, ts in list(lru.items()):
            if now - ts > ttl:
                to_delete.append(path)
            else:
                break  # entries are ordered oldest-first; stop at first fresh entry

        for path in to_delete:
            self.artifacts.pop(path, None)
            lru.pop(path, None)
            logger.debug("boundedartifactservice_ttl_evicted_path", path=path)

        # Enforce capacity cap (LRU eviction)
        while len(lru) > self.max_paths:
            oldest_path, _ = lru.popitem(last=False)
            self.artifacts.pop(oldest_path, None)
            logger.info(
                "boundedartifactservice_lru_evicted_path_cap",
                max_paths=self.max_paths,
                oldest_path=oldest_path,
            )

    async def save_artifact(
        self,
        *,
        app_name: str,
        user_id: str,
        filename: str,
        artifact: types.Part,
        session_id: str | None = None,
        custom_metadata: dict[str, Any] | None = None,
    ) -> int:
        self._evict_stale_and_overflow()
        version = await super().save_artifact(
            app_name=app_name,
            user_id=user_id,
            filename=filename,
            artifact=artifact,
            session_id=session_id,
            custom_metadata=custom_metadata,
        )
        # Record path access after the parent has stored it.
        path = self._artifact_path(app_name, user_id, filename, session_id)
        self._lru_access(path)
        return version
