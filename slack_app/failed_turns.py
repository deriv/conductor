"""Durable stash of Slack turns that never reached the ADK server.

Thread context lives exclusively in the ADK session (persisted in Supabase
``storage_messages``); the bot deliberately never re-reads the Slack
transcript.  When a turn dies with a *connect-phase* transport error —
``httpx.ConnectError``, ``httpx.ConnectTimeout``, ``httpx.PoolTimeout`` — the
request never left the client, so the server never appended the user message
to the session.  The next message in the thread would then run against an
empty history ("no prior context visible").

This module persists those lost turns keyed by ``thread_ts`` so the next
message in the same thread can replay them as context.  Supabase-backed in
production so a rolling bot update does not lose stashed turns; in-memory for
tests and local runs.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from src.config.settings import settings
from src.logging import get_logger
from src.supabase.client import create_patched_client

from .in_flight import _updated_at_is_stale, _utc_now_iso

logger = get_logger(__name__)

TABLE = "slack_failed_turns"


@dataclass
class FailedTurn:
    """Lost user turn(s) for one Slack thread, oldest query first."""

    thread_ts: str
    channel_id: str
    queries: list[str] = field(default_factory=list)
    error_type: str = ""
    updated_at: str = ""

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> FailedTurn:
        queries = row.get("failed_queries") or []
        return cls(
            thread_ts=row["thread_ts"],
            channel_id=row["channel_id"],
            queries=[str(q) for q in queries],
            error_type=row.get("error_type") or "",
            updated_at=row.get("updated_at") or "",
        )

    def to_row(self) -> dict[str, Any]:
        return {
            "thread_ts": self.thread_ts,
            "channel_id": self.channel_id,
            "failed_queries": list(self.queries),
            "error_type": self.error_type,
            "updated_at": _utc_now_iso(),
        }


class FailedTurnStore(Protocol):
    def add(
        self, thread_ts: str, channel_id: str, query: str, error_type: str
    ) -> None: ...

    def pop(self, thread_ts: str, max_age_seconds: float) -> list[str]:
        """Return and remove stashed queries, or ``[]`` when missing/stale."""
        ...


class InMemoryFailedTurnStore:
    """Process-local store for tests (and when Supabase is not configured)."""

    def __init__(self) -> None:
        self.rows: dict[str, FailedTurn] = {}

    def add(self, thread_ts: str, channel_id: str, query: str, error_type: str) -> None:
        row = self.rows.get(thread_ts)
        if row is None:
            row = FailedTurn(thread_ts=thread_ts, channel_id=channel_id)
            self.rows[thread_ts] = row
        row.queries.append(query)
        row.error_type = error_type
        row.updated_at = _utc_now_iso()

    def pop(self, thread_ts: str, max_age_seconds: float) -> list[str]:
        row = self.rows.pop(thread_ts, None)
        if row is None:
            return []
        if _updated_at_is_stale(row.updated_at, max_age_seconds):
            logger.info(
                "slack_failed_turn_dropped_stale",
                thread_ts=thread_ts,
                stashed=len(row.queries),
            )
            return []
        return row.queries


class SupabaseFailedTurnStore:
    """Supabase-backed store so a new Slack-bot replica sees stashed turns."""

    def __init__(self) -> None:
        if not settings.CORE_AUTOMATION_SUPABASE_API_KEY:
            raise ValueError(
                "CORE_AUTOMATION_SUPABASE_API_KEY is required for slack failed turns"
            )
        self._client = create_patched_client(
            settings.CORE_AUTOMATION_SUPABASE_URL,
            settings.CORE_AUTOMATION_SUPABASE_API_KEY,
            timeout=settings.SLACK_DURABLE_STORE_TIMEOUT_SECONDS,
        )

    def add(self, thread_ts: str, channel_id: str, query: str, error_type: str) -> None:
        # The bot never runs two turns in one thread concurrently (the
        # in-flight ``is_owned`` guard), so read-modify-write cannot race.
        existing = self._get(thread_ts)
        turn = existing or FailedTurn(thread_ts=thread_ts, channel_id=channel_id)
        turn.queries.append(query)
        turn.error_type = error_type
        self._client.table(TABLE).upsert(turn.to_row()).execute()

    def pop(self, thread_ts: str, max_age_seconds: float) -> list[str]:
        turn = self._get(thread_ts)
        if turn is None:
            return []
        self._client.table(TABLE).delete().eq("thread_ts", thread_ts).execute()
        if _updated_at_is_stale(turn.updated_at, max_age_seconds):
            logger.info(
                "slack_failed_turn_dropped_stale",
                thread_ts=thread_ts,
                stashed=len(turn.queries),
            )
            return []
        return turn.queries

    def _get(self, thread_ts: str) -> FailedTurn | None:
        response = (
            self._client.table(TABLE)
            .select("*")
            .eq("thread_ts", thread_ts)
            .limit(1)
            .execute()
        )
        rows = response.data or []
        if not rows:
            return None
        return FailedTurn.from_row(rows[0])


def default_failed_turn_store() -> FailedTurnStore:
    """Supabase when credentials exist; otherwise in-memory (tests / local only).

    Mirrors :func:`slack_app.in_flight.default_in_flight_store`: production
    must not silently fall back to memory, or a rolling bot update would lose
    every stashed turn.
    """
    if settings.CORE_AUTOMATION_SUPABASE_API_KEY:
        return SupabaseFailedTurnStore()
    logger.warning(
        "slack_failed_turn_store_memory_only_no_CORE_AUTOMATION_SUPABASE_API_KEY"
    )
    return InMemoryFailedTurnStore()
