"""Supabase-backed store for the CI browser job queue."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from src.config.settings import settings
from src.logging import get_logger
from src.supabase.client import create_patched_client
from src.supabase.retry import _execute_with_retry
from supabase import Client

logger = get_logger(__name__)

TABLE = "ci_browser_jobs"


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _rpc_job_row(data: Any) -> dict[str, Any] | None:
    """Normalize a PostgREST composite ROWTYPE (object or one-element list)."""
    if isinstance(data, list):
        data = data[0] if data else None
    if not data or not data.get("id"):
        return None
    return data


class CiBrowserJobStore:
    """Persists CI browser job-queue rows to the shared Conductor Supabase instance.

    Uses ``CORE_AUTOMATION_SUPABASE_URL`` / ``CORE_AUTOMATION_SUPABASE_API_KEY``
    — the same credentials every GitHub Actions dispatch workflow that submits
    a job already carries — so a row written there is visible here with no
    new secrets. See ``src/cron/store.py``'s ``CronJobStore`` for the sibling
    pattern this mirrors.
    """

    def __init__(self) -> None:
        if not settings.CORE_AUTOMATION_SUPABASE_API_KEY:
            raise ValueError(
                "CORE_AUTOMATION_SUPABASE_API_KEY is required for the CI "
                "browser job store but is not set."
            )
        self._client: Client = create_patched_client(
            settings.CORE_AUTOMATION_SUPABASE_URL,
            settings.CORE_AUTOMATION_SUPABASE_API_KEY,
        )
        # Heartbeats and the claim loop run on dedicated threads so an
        # agent/tool that blocks the server event loop cannot starve claiming
        # or look like a dead worker. Each thread gets its own sync client;
        # Supabase clients are not thread-safe.
        self._heartbeat_client: Client = create_patched_client(
            settings.CORE_AUTOMATION_SUPABASE_URL,
            settings.CORE_AUTOMATION_SUPABASE_API_KEY,
        )
        self._poll_client: Client = create_patched_client(
            settings.CORE_AUTOMATION_SUPABASE_URL,
            settings.CORE_AUTOMATION_SUPABASE_API_KEY,
        )

    def claim_next_sync(self) -> dict[str, Any] | None:
        """Atomically claim the oldest pending job. Safe on the poller thread."""
        response = self._poll_client.rpc("ci_browser_jobs_claim_next", {}).execute()
        return _rpc_job_row(response.data)

    async def claim_next(self) -> dict[str, Any] | None:
        """Atomically claim the oldest pending job, marking it 'running'.

        Backed by the ``ci_browser_jobs_claim_next()`` SQL function
        (``FOR UPDATE SKIP LOCKED``), so concurrent pollers across replicas
        never claim the same job twice. Returns None when no pending job
        exists.
        """
        response = await _execute_with_retry(
            self._client.rpc("ci_browser_jobs_claim_next", {}).execute,
            "claim_next",
        )
        return _rpc_job_row(response.data)

    def heartbeat(self, job_id: str) -> bool:
        """Bump ``updated_at`` on a still-running job.

        Returns False when the row is no longer ``running`` (cancelled, failed,
        or already interrupted) so the poller can abort the agent turn.
        """
        response = (
            self._heartbeat_client.table(TABLE)
            .update({"updated_at": _utc_now_iso()}, count="exact")
            .eq("id", job_id)
            .eq("status", "running")
            .execute()
        )
        count = getattr(response, "count", None)
        if count is not None:
            return count > 0
        return bool(getattr(response, "data", None))

    def is_running(self, job_id: str) -> bool:
        """True only while the row is still ``running`` (Builder Stop check)."""
        response = (
            self._heartbeat_client.table(TABLE)
            .select("status")
            .eq("id", job_id)
            .limit(1)
            .execute()
        )
        rows = getattr(response, "data", None) or []
        return bool(rows) and rows[0].get("status") == "running"

    async def mark_done(self, job_id: str, *, status: str, result_text: str) -> None:
        """Record the terminal status for a still-running job.

        Filters on ``status='running'`` so a late worker cannot overwrite a
        failure already written by the client stale-check or shutdown path.
        """
        await _execute_with_retry(
            self._client.table(TABLE)
            .update(
                {
                    "status": status,
                    "result_text": result_text,
                    "updated_at": _utc_now_iso(),
                }
            )
            .eq("id", job_id)
            .eq("status", "running")
            .execute,
            "mark_done",
        )
        logger.info("ci_browser_jobs_mark_done", job_id=job_id, status=status)

    def cancel_running_sync(self, job_id: str, *, result_text: str) -> bool:
        """Cancel a still-running job from the heartbeat thread."""
        response = (
            self._heartbeat_client.table(TABLE)
            .update(
                {
                    "status": "cancelled",
                    "result_text": result_text,
                    "updated_at": _utc_now_iso(),
                },
                count="exact",
            )
            .eq("id", job_id)
            .eq("status", "running")
            .execute()
        )
        count = getattr(response, "count", None)
        if count is not None:
            return count > 0
        return bool(getattr(response, "data", None))

    async def fail_running(self, job_id: str, *, result_text: str) -> None:
        """Fail a still-running job (redeploy / worker drain)."""
        await self.mark_done(job_id, status="failed", result_text=result_text)

    async def mark_interrupted(self, job_id: str) -> None:
        """Release a running job so another replica can continue it.

        Rows with no session ids cannot be resumed. Fail those instead of
        leaving ``interrupted`` — ``claim_next`` rewrites status to
        ``running``, so the poller would otherwise mint a new session and
        replay the original prompt.
        """
        response = await _execute_with_retry(
            self._client.table(TABLE)
            .update(
                {
                    "status": "interrupted",
                    "updated_at": _utc_now_iso(),
                },
                count="exact",
            )
            .eq("id", job_id)
            .eq("status", "running")
            .not_.is_("session_id", "null")
            .not_.is_("user_id", "null")
            .execute,
            "mark_interrupted",
        )
        count = getattr(response, "count", None)
        updated = (
            count > 0 if count is not None else bool(getattr(response, "data", None))
        )
        if updated:
            logger.info("ci_browser_jobs_mark_interrupted", job_id=job_id)
            return
        await self.fail_running(
            job_id,
            result_text="Interrupted before a session was saved.",
        )

    def list_by_review_cycle(
        self, *, correlation_id: str, cycle: str
    ) -> list[dict[str, Any]]:
        """Jobs that share a spec-to-PR review-fix correlation + cycle."""
        if not correlation_id or not cycle:
            return []
        response = (
            self._client.table(TABLE)
            .select("id,status,dashboard,result_text,force_agent")
            .filter("dashboard->>correlation_id", "eq", correlation_id)
            .filter("dashboard->>cycle", "eq", str(cycle))
            .execute()
        )
        rows = response.data or []
        return [row for row in rows if isinstance(row, dict) and row.get("id")]

    def reap_stale_sync(self, stale_after_seconds: int = 60) -> list[dict[str, Any]]:
        """Fail unclaimed pending jobs and release lost running workers."""
        response = self._poll_client.rpc(
            "ci_browser_jobs_reap_stale",
            {"p_stale_after_seconds": stale_after_seconds},
        ).execute()
        rows = response.data
        if not rows:
            return []
        if isinstance(rows, dict):
            return [rows] if rows.get("id") else []
        return [row for row in rows if isinstance(row, dict) and row.get("id")]

    async def save_session(self, job_id: str, *, user_id: str, session_id: str) -> bool:
        """Persist ADK session identity so a later replica can continue.

        Only writes while the row is still ``running``. A concurrent stop()
        must not get ids on a terminal row (that would skip finalize on cancel).
        """
        response = await _execute_with_retry(
            self._client.table(TABLE)
            .update(
                {
                    "user_id": user_id,
                    "session_id": session_id,
                    "updated_at": _utc_now_iso(),
                },
                count="exact",
            )
            .eq("id", job_id)
            .eq("status", "running")
            .execute,
            "save_session",
        )
        count = getattr(response, "count", None)
        return count > 0 if count is not None else bool(getattr(response, "data", None))

    async def update_progress(self, job_id: str, progress: dict[str, Any]) -> None:
        """Write live thinking onto the job row. Does not touch dashboard JSON."""
        await _execute_with_retry(
            self._client.table(TABLE)
            .update({"progress": progress})
            .eq("id", job_id)
            .eq("status", "running")
            .execute,
            "update_progress",
        )
