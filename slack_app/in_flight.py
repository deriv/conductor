"""Durable in-flight Slack turns so a new bot replica can resume after SIGTERM."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from src.config.settings import settings
from src.logging import get_logger
from src.supabase.client import create_patched_client
from src.supabase.retry import run_sync_supabase_with_retry

logger = get_logger(__name__)

TABLE = "slack_in_flight_turns"
STATUS_RUNNING = "running"
STATUS_INTERRUPTED = "interrupted"
# Columns that existed before owner/stop/plan. Used if this replica starts
# before that migration is applied so persist/claim/release still work.
_LEGACY_ROW_KEYS = frozenset(
    {
        "thread_ts",
        "channel_id",
        "session_id",
        "user_id",
        "slack_user_id",
        "team_id",
        "stop_button_ts",
        "stream_ts",
        "stream_text",
        "auth_context",
        "status",
        "updated_at",
    }
)


def replica_owner_id() -> str:
    """Stable-enough id for this process (k8s pod name, else ``local``)."""
    return (
        os.environ.get("HOSTNAME") or os.environ.get("POD_NAME") or "local"
    ).strip() or "local"


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _updated_at_is_stale(updated_at: str, max_age_seconds: float) -> bool:
    """True when ``updated_at`` is a parseable timestamp older than ``max_age_seconds``.

    Missing/unparseable timestamps are kept: a live upsert that failed to stamp
    must not be swept as stale.
    """
    if not updated_at or max_age_seconds <= 0:
        return False
    try:
        ts = datetime.fromisoformat(updated_at.replace("Z", "+00:00"))
    except ValueError:
        return False
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=UTC)
    return (datetime.now(UTC) - ts).total_seconds() >= max_age_seconds


@dataclass
class InFlightTurn:
    """One interactive Slack agent turn that a replica owns or has released."""

    thread_ts: str
    channel_id: str
    session_id: str
    user_id: str
    slack_user_id: str = ""
    team_id: str = ""
    stop_button_ts: str | None = None
    stream_ts: str | None = None
    stream_text: str = ""
    auth_context: dict[str, Any] | None = None
    status: str = STATUS_RUNNING
    owner_id: str = ""
    stop_requested: bool = False
    stop_requested_by: str = ""
    plan_ts: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)
    updated_at: str = ""

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> InFlightTurn:
        return cls(
            thread_ts=row["thread_ts"],
            channel_id=row["channel_id"],
            session_id=row["session_id"],
            user_id=row["user_id"],
            slack_user_id=row.get("slack_user_id") or "",
            team_id=row.get("team_id") or "",
            stop_button_ts=row.get("stop_button_ts"),
            stream_ts=row.get("stream_ts"),
            stream_text=row.get("stream_text") or "",
            auth_context=row.get("auth_context"),
            status=row.get("status") or STATUS_RUNNING,
            owner_id=row.get("owner_id") or "",
            stop_requested=bool(row.get("stop_requested")),
            stop_requested_by=row.get("stop_requested_by") or "",
            plan_ts=row.get("plan_ts"),
            updated_at=row.get("updated_at") or "",
        )

    def to_row(self) -> dict[str, Any]:
        return {
            "thread_ts": self.thread_ts,
            "channel_id": self.channel_id,
            "session_id": self.session_id,
            "user_id": self.user_id,
            "slack_user_id": self.slack_user_id,
            "team_id": self.team_id,
            "stop_button_ts": self.stop_button_ts,
            "stream_ts": self.stream_ts,
            "stream_text": self.stream_text,
            "auth_context": self.auth_context,
            "status": self.status,
            "owner_id": self.owner_id,
            "stop_requested": self.stop_requested,
            "stop_requested_by": self.stop_requested_by or None,
            "plan_ts": self.plan_ts,
            "updated_at": _utc_now_iso(),
        }


class InFlightStore(Protocol):
    def upsert(self, turn: InFlightTurn) -> None: ...
    def get(self, thread_ts: str) -> InFlightTurn | None: ...
    def is_owned(self, thread_ts: str) -> bool: ...
    def update_stream(
        self, thread_ts: str, stream_ts: str | None, stream_text: str
    ) -> None: ...
    def update_auth_context(
        self, thread_ts: str, auth_context: dict[str, Any] | None
    ) -> None: ...
    def update_plan_ts(self, thread_ts: str, plan_ts: str | None) -> None: ...
    def request_stop(self, thread_ts: str, stopped_by: str = "") -> bool: ...
    def mark_running_interrupted(self, owner_id: str) -> None: ...
    def claim_interrupted(self, owner_id: str = "") -> list[InFlightTurn]: ...
    def delete(self, thread_ts: str) -> None: ...
    def delete_stale(self, max_age_seconds: float) -> int: ...


class InMemoryInFlightStore:
    """Process-local store for tests (and when Supabase is not configured)."""

    def __init__(self) -> None:
        self.rows: dict[str, InFlightTurn] = {}

    def upsert(self, turn: InFlightTurn) -> None:
        if not turn.updated_at:
            turn.updated_at = _utc_now_iso()
        self.rows[turn.thread_ts] = turn

    def get(self, thread_ts: str) -> InFlightTurn | None:
        return self.rows.get(thread_ts)

    def is_owned(self, thread_ts: str) -> bool:
        row = self.rows.get(thread_ts)
        return row is not None and row.status in {
            STATUS_RUNNING,
            STATUS_INTERRUPTED,
        }

    def update_stream(
        self, thread_ts: str, stream_ts: str | None, stream_text: str
    ) -> None:
        row = self.rows.get(thread_ts)
        if row is None:
            return
        row.stream_ts = stream_ts
        row.stream_text = stream_text

    def update_auth_context(
        self, thread_ts: str, auth_context: dict[str, Any] | None
    ) -> None:
        row = self.rows.get(thread_ts)
        if row is None:
            return
        row.auth_context = auth_context

    def update_plan_ts(self, thread_ts: str, plan_ts: str | None) -> None:
        row = self.rows.get(thread_ts)
        if row is None:
            return
        row.plan_ts = plan_ts

    def request_stop(self, thread_ts: str, stopped_by: str = "") -> bool:
        row = self.rows.get(thread_ts)
        if row is None:
            return False
        row.stop_requested = True
        row.stop_requested_by = stopped_by
        return True

    def mark_running_interrupted(self, owner_id: str) -> None:
        for row in self.rows.values():
            if row.status != STATUS_RUNNING:
                continue
            if row.owner_id == owner_id or not row.owner_id:
                row.status = STATUS_INTERRUPTED

    def claim_interrupted(self, owner_id: str = "") -> list[InFlightTurn]:
        claimed: list[InFlightTurn] = []
        for row in self.rows.values():
            if row.status == STATUS_INTERRUPTED:
                row.status = STATUS_RUNNING
                if owner_id:
                    row.owner_id = owner_id
                claimed.append(row)
        return claimed

    def delete(self, thread_ts: str) -> None:
        self.rows.pop(thread_ts, None)

    def delete_stale(self, max_age_seconds: float) -> int:
        stale = [
            ts
            for ts, row in self.rows.items()
            if _updated_at_is_stale(row.updated_at, max_age_seconds)
        ]
        for ts in stale:
            self.rows.pop(ts, None)
        return len(stale)


class SupabaseInFlightStore:
    """Supabase-backed store so a new Slack-bot replica can claim interrupted turns.

    Every call gets a short explicit timeout (``SLACK_DURABLE_STORE_TIMEOUT_SECONDS``)
    and one capped retry on transient errors: these calls sit on the Slack
    pickup path, so a wedged Supabase must fail fast and degrade (the run
    continues; only durable resume is lost), never stall the dispatch pool.
    """

    def __init__(self) -> None:
        if not settings.CORE_AUTOMATION_SUPABASE_API_KEY:
            raise ValueError(
                "CORE_AUTOMATION_SUPABASE_API_KEY is required for slack in-flight turns"
            )
        self._client = create_patched_client(
            settings.CORE_AUTOMATION_SUPABASE_URL,
            settings.CORE_AUTOMATION_SUPABASE_API_KEY,
            timeout=settings.SLACK_DURABLE_STORE_TIMEOUT_SECONDS,
        )

    def upsert(self, turn: InFlightTurn) -> None:
        row = turn.to_row()
        try:
            run_sync_supabase_with_retry(
                lambda: self._client.table(TABLE).upsert(row).execute(),
                context="in_flight_upsert",
            )
            return
        except Exception as exc:
            logger.warning(
                "slack_in_flight_upsert_retrying_legacy_columns",
                error=str(exc),
            )
        legacy = {k: v for k, v in row.items() if k in _LEGACY_ROW_KEYS}
        run_sync_supabase_with_retry(
            lambda: self._client.table(TABLE).upsert(legacy).execute(),
            context="in_flight_upsert_legacy",
        )

    def get(self, thread_ts: str) -> InFlightTurn | None:
        response = run_sync_supabase_with_retry(
            lambda: (
                self._client.table(TABLE)
                .select("*")
                .eq("thread_ts", thread_ts)
                .limit(1)
                .execute()
            ),
            context="in_flight_get",
        )
        rows = response.data or []
        if not rows:
            return None
        return InFlightTurn.from_row(rows[0])

    def is_owned(self, thread_ts: str) -> bool:
        row = self.get(thread_ts)
        return row is not None and row.status in {
            STATUS_RUNNING,
            STATUS_INTERRUPTED,
        }

    def update_stream(
        self, thread_ts: str, stream_ts: str | None, stream_text: str
    ) -> None:
        run_sync_supabase_with_retry(
            lambda: (
                self._client.table(TABLE)
                .update(
                    {
                        "stream_ts": stream_ts,
                        "stream_text": stream_text,
                        "updated_at": _utc_now_iso(),
                    }
                )
                .eq("thread_ts", thread_ts)
                .execute()
            ),
            context="in_flight_update_stream",
        )

    def update_auth_context(
        self, thread_ts: str, auth_context: dict[str, Any] | None
    ) -> None:
        run_sync_supabase_with_retry(
            lambda: (
                self._client.table(TABLE)
                .update(
                    {
                        "auth_context": auth_context,
                        "updated_at": _utc_now_iso(),
                    }
                )
                .eq("thread_ts", thread_ts)
                .execute()
            ),
            context="in_flight_update_auth_context",
        )

    def update_plan_ts(self, thread_ts: str, plan_ts: str | None) -> None:
        run_sync_supabase_with_retry(
            lambda: (
                self._client.table(TABLE)
                .update({"plan_ts": plan_ts, "updated_at": _utc_now_iso()})
                .eq("thread_ts", thread_ts)
                .execute()
            ),
            context="in_flight_update_plan_ts",
        )

    def request_stop(self, thread_ts: str, stopped_by: str = "") -> bool:
        result = run_sync_supabase_with_retry(
            lambda: (
                self._client.table(TABLE)
                .update(
                    {
                        "stop_requested": True,
                        "stop_requested_by": stopped_by or None,
                        "updated_at": _utc_now_iso(),
                    }
                )
                .eq("thread_ts", thread_ts)
                .execute()
            ),
            context="in_flight_request_stop",
        )
        return bool(result.data)

    def mark_running_interrupted(self, owner_id: str) -> None:
        now = _utc_now_iso()
        payload = {"status": STATUS_INTERRUPTED, "updated_at": now}
        try:
            run_sync_supabase_with_retry(
                lambda: (
                    self._client.table(TABLE)
                    .update(payload)
                    .eq("status", STATUS_RUNNING)
                    .eq("owner_id", owner_id)
                    .execute()
                ),
                context="in_flight_interrupt_owned",
            )
            # Rows persisted before owner_id existed; only the shutting-down
            # replica calls this, so they belong to the exiting process.
            run_sync_supabase_with_retry(
                lambda: (
                    self._client.table(TABLE)
                    .update(payload)
                    .eq("status", STATUS_RUNNING)
                    .eq("owner_id", "")
                    .execute()
                ),
                context="in_flight_interrupt_unowned",
            )
        except Exception as exc:
            # Missing owner_id column (migration not applied yet) must not
            # leave running rows unreleased — that blocks the new replica.
            logger.warning(
                "slack_in_flight_owner_scoped_interrupt_failed_marking_all",
                error=str(exc),
            )
            run_sync_supabase_with_retry(
                lambda: (
                    self._client.table(TABLE)
                    .update(payload)
                    .eq("status", STATUS_RUNNING)
                    .execute()
                ),
                context="in_flight_interrupt_all",
            )

    def claim_interrupted(self, owner_id: str = "") -> list[InFlightTurn]:
        response = run_sync_supabase_with_retry(
            lambda: (
                self._client.table(TABLE)
                .select("*")
                .eq("status", STATUS_INTERRUPTED)
                .execute()
            ),
            context="in_flight_claim_list",
        )
        claimed: list[InFlightTurn] = []
        for raw in response.data or []:
            claimed_turn = self._claim_one(raw["thread_ts"], owner_id)
            if claimed_turn is not None:
                claimed.append(claimed_turn)
        return claimed

    def _claim_one(self, thread_ts: str, owner_id: str) -> InFlightTurn | None:
        patch: dict[str, Any] = {
            "status": STATUS_RUNNING,
            "updated_at": _utc_now_iso(),
        }
        if owner_id:
            patch["owner_id"] = owner_id
        result = self._execute_claim(thread_ts, patch)
        if result is None and "owner_id" in patch:
            patch.pop("owner_id")
            result = self._execute_claim(thread_ts, patch)
        if result is None or not result.data:
            return None
        return InFlightTurn.from_row(result.data[0])

    def _execute_claim(self, thread_ts: str, patch: dict[str, Any]) -> Any | None:
        try:
            return run_sync_supabase_with_retry(
                lambda: (
                    self._client.table(TABLE)
                    .update(patch)
                    .eq("thread_ts", thread_ts)
                    .eq("status", STATUS_INTERRUPTED)
                    .execute()
                ),
                context="in_flight_claim_one",
            )
        except Exception as exc:
            logger.warning(
                "slack_in_flight_claim_update_failed",
                thread_ts=thread_ts,
                error=str(exc),
            )
            return None

    def delete(self, thread_ts: str) -> None:
        run_sync_supabase_with_retry(
            lambda: self._client.table(TABLE)
            .delete()
            .eq("thread_ts", thread_ts)
            .execute(),
            context="in_flight_delete",
        )

    def delete_stale(self, max_age_seconds: float) -> int:
        if max_age_seconds <= 0:
            return 0
        cutoff = datetime.now(UTC) - timedelta(seconds=max_age_seconds)
        result = run_sync_supabase_with_retry(
            lambda: (
                self._client.table(TABLE)
                .delete()
                .lt("updated_at", cutoff.isoformat())
                .execute()
            ),
            context="in_flight_delete_stale",
        )
        return len(result.data or [])


def default_in_flight_store() -> InFlightStore:
    """Supabase when credentials exist; otherwise in-memory (tests / local only).

    Production must not fall back to memory: a rolling bot update would then
    lose every in-flight thread. If the API key is set, construction errors
    must crash the new replica so Kubernetes keeps the old Ready pod.
    """
    if settings.CORE_AUTOMATION_SUPABASE_API_KEY:
        return SupabaseInFlightStore()
    logger.warning(
        "slack_in_flight_store_memory_only_no_CORE_AUTOMATION_SUPABASE_API_KEY"
    )
    return InMemoryInFlightStore()
