"""Supabase persistence for bughunt transcripts, tasks, and Slack sync."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from src.config.settings import settings
from src.logging import get_logger
from src.tools.supabase_kb_client import supabase_with_retry
from supabase import Client, create_client

logger = get_logger(__name__)

_TRANSCRIPTS_TABLE = "bughunt_transcripts"
_TASKS_TABLE = "bughunt_tasks"
_MESSAGES_TABLE = "slack_messages"
_SYNC_TABLE = "slack_channel_sync"
_IMAGE_NOTES_TABLE = "bughunt_image_notes"
_store: BughuntStore | None = None


class BughuntStore:
    """CRUD for bughunt transcripts, tasks, Slack messages, and image notes."""

    def __init__(self, client: Client | None = None) -> None:
        if client is not None:
            self._client = client
            return

        if not settings.CORE_AUTOMATION_SUPABASE_API_KEY:
            raise ValueError(
                "CORE_AUTOMATION_SUPABASE_API_KEY is required for bughunt storage."
            )
        self._client = create_client(
            settings.CORE_AUTOMATION_SUPABASE_URL,
            settings.CORE_AUTOMATION_SUPABASE_API_KEY,
        )

    def create_transcript(
        self,
        *,
        session_id: str | None,
        slack_channel_id: str,
        slack_channel_name: str,
        slack_thread_ts: str | None,
        requested_by: str | None,
        lookback_days: int,
        message_count: int,
        transcript_text: str | None,
        preview_text: str,
        executor_dump_path: str | None,
        window_oldest_ts: str | None = None,
        window_latest_ts: str | None = None,
    ) -> dict[str, Any]:
        row: dict[str, Any] = {
            "session_id": session_id,
            "app_name": "bughunt_agent",
            "slack_channel_id": slack_channel_id,
            "slack_channel_name": slack_channel_name,
            "slack_thread_ts": slack_thread_ts,
            "requested_by": requested_by,
            "lookback_days": max(0, lookback_days),
            "message_count": max(0, message_count),
            "transcript_text": transcript_text,
            "preview_text": preview_text,
            "executor_dump_path": executor_dump_path,
            "window_oldest_ts": window_oldest_ts,
            "window_latest_ts": window_latest_ts,
        }
        result = supabase_with_retry(
            self._client.table(_TRANSCRIPTS_TABLE).insert(row).execute,
            "bughunt_create_transcript",
        )
        data = result.data or []
        if not data:
            raise RuntimeError("insert bughunt_transcripts returned no row")
        return data[0]

    def update_transcript(
        self, transcript_id: str, patch: dict[str, Any]
    ) -> dict[str, Any] | None:
        """Patch fields on a transcript row (message_count, window bounds, …)."""
        if not patch:
            return self.get_transcript(transcript_id)
        result = supabase_with_retry(
            self._client.table(_TRANSCRIPTS_TABLE)
            .update(patch)
            .eq("id", transcript_id)
            .execute,
            "bughunt_update_transcript",
        )
        rows = result.data or []
        return rows[0] if rows else None

    def get_transcript(self, transcript_id: str) -> dict[str, Any] | None:
        result = supabase_with_retry(
            self._client.table(_TRANSCRIPTS_TABLE)
            .select("*")
            .eq("id", transcript_id)
            .limit(1)
            .execute,
            "bughunt_get_transcript",
        )
        rows = result.data or []
        return rows[0] if rows else None

    def upsert_messages(
        self, channel_id: str, rows: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """Upsert message rows keyed by ``(channel_id, ts)``.

        Dedupes by ``ts`` within the batch (last wins). Postgres rejects a single
        ``ON CONFLICT DO UPDATE`` that touches the same key twice — Slack thread
        broadcasts often appear in both ``conversations.history`` and replies.
        """
        if not rows:
            return []
        by_ts: dict[str, dict[str, Any]] = {}
        for row in rows:
            ts = str(row.get("ts") or "")
            if not ts:
                continue
            by_ts[ts] = {**row, "channel_id": channel_id, "ts": ts}
        payload = list(by_ts.values())
        if not payload:
            return []
        result = supabase_with_retry(
            self._client.table(_MESSAGES_TABLE)
            .upsert(payload, on_conflict="channel_id,ts")
            .execute,
            "bughunt_upsert_messages",
        )
        return result.data or []

    def get_sync_state(self, channel_id: str) -> dict[str, Any] | None:
        result = supabase_with_retry(
            self._client.table(_SYNC_TABLE)
            .select("*")
            .eq("channel_id", channel_id)
            .limit(1)
            .execute,
            "bughunt_get_sync_state",
        )
        rows = result.data or []
        return rows[0] if rows else None

    def advance_watermark(
        self,
        *,
        channel_id: str,
        channel_name: str,
        oldest_ts: str | None,
        latest_ts: str | None,
    ) -> dict[str, Any]:
        """Upsert the per-channel sync watermark."""
        existing = self.get_sync_state(channel_id)
        merged_oldest = oldest_ts
        if existing and existing.get("oldest_ts"):
            if not oldest_ts or float(existing["oldest_ts"]) < float(oldest_ts):
                merged_oldest = existing["oldest_ts"]
        merged_latest = latest_ts
        if existing and existing.get("latest_ts"):
            if not latest_ts or float(existing["latest_ts"]) > float(latest_ts):
                merged_latest = existing["latest_ts"]
        row = {
            "channel_id": channel_id,
            "channel_name": channel_name,
            "oldest_ts": merged_oldest,
            "latest_ts": merged_latest,
            "last_synced_at": datetime.now(tz=UTC).isoformat(),
        }
        result = supabase_with_retry(
            self._client.table(_SYNC_TABLE)
            .upsert(row, on_conflict="channel_id")
            .execute,
            "bughunt_advance_watermark",
        )
        data = result.data or []
        if not data:
            raise RuntimeError("upsert slack_channel_sync returned no row")
        return data[0]

    def get_messages_window(
        self,
        channel_id: str,
        *,
        oldest_ts: str | None = None,
        latest_ts: str | None = None,
        limit: int = 500,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        """Return messages in ts order within an optional Slack-ts window."""
        query = (
            self._client.table(_MESSAGES_TABLE)
            .select("*")
            .eq("channel_id", channel_id)
            .order("ts", desc=False)
            .range(offset, offset + max(0, limit) - 1)
        )
        if oldest_ts:
            query = query.gte("ts", oldest_ts)
        if latest_ts:
            query = query.lte("ts", latest_ts)
        result = supabase_with_retry(query.execute, "bughunt_get_messages_window")
        return result.data or []

    def get_image_notes(self, file_ids: list[str]) -> dict[str, dict[str, Any]]:
        """Return ``{file_id: note_row}`` for any cached image descriptions."""
        ids = [fid for fid in file_ids if fid]
        if not ids:
            return {}
        result = supabase_with_retry(
            self._client.table(_IMAGE_NOTES_TABLE)
            .select("*")
            .in_("file_id", ids)
            .execute,
            "bughunt_get_image_notes",
        )
        return {row["file_id"]: row for row in (result.data or [])}

    def put_image_note(
        self,
        *,
        file_id: str,
        channel_id: str,
        message_ts: str,
        description: str,
        model: str,
    ) -> dict[str, Any]:
        row = {
            "file_id": file_id,
            "channel_id": channel_id,
            "message_ts": message_ts,
            "description": description,
            "model": model,
            "described_at": datetime.now(tz=UTC).isoformat(),
        }
        result = supabase_with_retry(
            self._client.table(_IMAGE_NOTES_TABLE)
            .upsert(row, on_conflict="file_id")
            .execute,
            "bughunt_put_image_note",
        )
        data = result.data or []
        if not data:
            raise RuntimeError("upsert bughunt_image_notes returned no row")
        return data[0]

    def list_tasks(
        self, channel_id: str | None, *, status: str | None = None, limit: int = 200
    ) -> list[dict[str, Any]]:
        """Return tasks newest first, optionally filtered by status.

        Pass ``channel_id=None`` to list tasks across every channel; otherwise
        results are scoped to the given channel.
        """
        query = self._client.table(_TASKS_TABLE).select("*")
        if channel_id is not None:
            query = query.eq("channel_id", channel_id)
        if status:
            query = query.eq("status", status)
        query = query.order("created_at", desc=True).limit(limit)
        result = supabase_with_retry(query.execute, "bughunt_list_tasks")
        return result.data or []

    def get_task(self, *, channel_id: str, task_id: str) -> dict[str, Any] | None:
        """Fetch a single task, scoped to channel_id (same scoping as update_task).

        Used to read-modify-write the ``source`` jsonb column (e.g. backfilling
        ``permalink``/``deep_link`` on an old task) without clobbering its other
        keys (``timestamp``, ``sender``, ...).
        """
        result = supabase_with_retry(
            self._client.table(_TASKS_TABLE)
            .select("*")
            .eq("id", task_id)
            .eq("channel_id", channel_id)
            .limit(1)
            .execute,
            "bughunt_get_task",
        )
        rows = result.data or []
        return rows[0] if rows else None

    def get_task_by_id(self, task_id: str) -> dict[str, Any] | None:
        """Fetch a single task by id only, with no channel scoping.

        Used to source a task's priority/bug_domain/category/status when
        computing GitHub issue labels at filing time, when the caller only
        has the task_id (not a security boundary — unlike ``update_task``,
        this is a read of an already-known, already-validated task).
        """
        result = supabase_with_retry(
            self._client.table(_TASKS_TABLE)
            .select("*")
            .eq("id", task_id)
            .limit(1)
            .execute,
            "bughunt_get_task_by_id",
        )
        rows = result.data or []
        return rows[0] if rows else None


def get_bughunt_store() -> BughuntStore:
    """Return the process-wide bughunt store."""
    global _store  # noqa: PLW0603
    if _store is None:
        _store = BughuntStore()
    return _store
