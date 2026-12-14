"""Periodic reconciler that re-indexes sessions whose memory save was lost.

Background memory saves (``save_session_to_memory_callback``) keep
``/run_sse`` stream-close latency at zero, but a hard kill (SIGKILL/OOM/node
loss) between turn end and save completion drops the save. This loop
periodically asks Supabase for sessions with recent text-bearing
``storage_messages`` rows that have no ``storage_memories`` row
(``unindexed_memory_sessions`` RPC) and re-runs ``add_session_to_memory``
for them — zero per-turn latency, no permanent memory loss.

Fingerprint dedup in ``SupabaseMemoryService`` makes re-saving an already
indexed session cheap, and the RPC's text-part filter keeps sessions with
no indexable messages from being re-selected forever.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

from google.adk.sessions.session import Session

from src.config.settings import settings
from src.logging import get_logger
from src.supabase.retry import _execute_with_retry

logger = get_logger(__name__)


class MemoryReconciler:
    """Background loop: sweep for unindexed sessions and re-save their memory."""

    def __init__(self, memory_service: Any) -> None:  # noqa: ANN401
        self._memory_service = memory_service
        self._stop = asyncio.Event()
        self._task: asyncio.Task | None = None

    async def reconcile_once(self) -> int:
        """Re-index one batch of sessions with unindexed messages; return count."""
        since = datetime.now(UTC) - timedelta(
            hours=settings.ADK_MEMORY_RECONCILE_LOOKBACK_HOURS
        )
        res = await _execute_with_retry(
            self._memory_service.supabase_client.rpc(
                "unindexed_memory_sessions",
                {
                    "since": since.isoformat(),
                    "max_sessions": settings.ADK_MEMORY_RECONCILE_BATCH_SIZE,
                },
            ).execute,
            "memory_reconciler:unindexed_sessions",
        )
        rows = list(res.data or [])
        for row in rows:
            session = Session(
                app_name=row["app_name"],
                user_id=row["user_email"],
                id=row["session_id"],
            )
            # Per-session lock + fingerprint dedup inside the service make this
            # safe alongside live background saves for the same session.
            await self._memory_service.add_session_to_memory(session=session)
        if rows:
            logger.info("memory_reconciler_reindexed_sessions", count=len(rows))
        return len(rows)

    async def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                await self.reconcile_once()
            except Exception as exc:  # noqa: BLE001
                logger.warning("memory_reconciler_sweep_failed", error=str(exc))
            try:
                await asyncio.wait_for(
                    self._stop.wait(),
                    timeout=settings.ADK_MEMORY_RECONCILE_INTERVAL_SECONDS,
                )
            except TimeoutError:
                pass

    def start(self) -> None:
        """Start the sweep loop (first sweep runs immediately)."""
        if self._task is None:
            self._task = asyncio.create_task(self._loop())
            logger.info(
                "memory_reconciler_started",
                interval_seconds=settings.ADK_MEMORY_RECONCILE_INTERVAL_SECONDS,
                lookback_hours=settings.ADK_MEMORY_RECONCILE_LOOKBACK_HOURS,
            )

    async def stop(self) -> None:
        """Stop after the current sweep finishes (bounded by the drain window)."""
        self._stop.set()
        if self._task is not None:
            await self._task
            self._task = None
        logger.info("memory_reconciler_stopped")
