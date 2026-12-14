"""Supabase-backed store for cron job persistence."""

from __future__ import annotations

import json
import random
import time
from collections.abc import Callable
from typing import Any

from postgrest.exceptions import APIError as PostgRESTAPIError

from src.config.settings import settings
from src.cron.models import CronJob
from src.logging import get_logger
from src.supabase.client import create_patched_client
from src.supabase.retry import RETRYABLE_NETWORK_EXCEPTIONS
from supabase import Client

logger = get_logger(__name__)


def _execute_with_retry(call: Callable[[], Any], context: str = "") -> Any:
    """Execute a Supabase query with retry on transient server/network errors (5xx, OSError, network)."""
    max_retries = settings.SUPABASE_MAX_RETRIES
    backoff_base = settings.SUPABASE_BACKOFF_BASE
    last_error: Exception | None = None
    for attempt in range(max_retries + 1):
        try:
            return call()
        except PostgRESTAPIError as exc:
            if exc.code and str(exc.code).startswith("4"):
                raise
            last_error = exc
        except RETRYABLE_NETWORK_EXCEPTIONS as exc:
            last_error = exc
        if attempt < max_retries:
            backoff = backoff_base * (2**attempt) + random.uniform(0, backoff_base)  # nosec B311
            logger.warning(
                "cron.store: transient error%s on attempt %d/%d — retrying in %.1fs: %s",
                f" [{context}]" if context else "",
                attempt + 1,
                max_retries + 1,
                backoff,
                last_error,
            )
            time.sleep(backoff)
    ctx = f" [{context}]" if context else ""
    raise RuntimeError(
        f"Supabase call failed after {max_retries + 1} attempts{ctx}: {last_error}"
    ) from last_error


# Scalar columns stored as top-level Supabase columns.
# All nested objects are stored as JSONB.
_SCALAR_COLS = {
    "id",
    "agent_id",
    "name",
    "enabled",
    "created_at_ms",
    "updated_at_ms",
    "created_by",
    "updated_by",
    "session_key",
    "session_target",
    "wake_mode",
}
_JSONB_COLS = {
    "schedule",
    "payload",
    "delivery",
    "state",
    "metadata",
    "active_run",
    "pending_trigger",
}
_JSONB_ALIASES = {
    "active_run": "activeRun",
    "pending_trigger": "pendingTrigger",
}


def _job_to_row(job: CronJob) -> dict:
    """Serialise a CronJob to a Supabase row dict."""
    data = job.model_dump(by_alias=False)
    # JSONB columns serialised with camelCase aliases so the stored JSON matches
    # the SQL column defaults (e.g. '{"consecutiveErrors":0}') and round-trips
    # correctly through _row_to_job which uses model_validate with alias keys.
    aliased = job.model_dump(by_alias=True, mode="json")
    row: dict = {}
    for col in _SCALAR_COLS:
        row[col] = data.get(col)
    for col in _JSONB_COLS:
        row[col] = aliased.get(_JSONB_ALIASES.get(col, col))
    return row


def _row_to_job(row: dict) -> CronJob:
    """Deserialise a Supabase row dict back to a CronJob."""
    # JSONB columns may come back as strings if the client doesn't auto-parse
    for col in _JSONB_COLS:
        if isinstance(row.get(col), str):
            row[col] = json.loads(row[col])
    # Map snake_case DB columns to CronJob field names (snake_case, not aliased)
    return CronJob.model_validate(
        {
            "id": row["id"],
            "agentId": row["agent_id"],
            "name": row["name"],
            "enabled": row["enabled"],
            "createdAtMs": row["created_at_ms"],
            "updatedAtMs": row["updated_at_ms"],
            "createdBy": row.get("created_by"),
            "updatedBy": row.get("updated_by"),
            "sessionKey": row.get("session_key"),
            "sessionTarget": row.get("session_target", "isolated"),
            "wakeMode": row.get("wake_mode", "skip"),
            "schedule": row["schedule"],
            "payload": row["payload"],
            "delivery": row.get("delivery", {"mode": "silent", "channel": "none"}),
            "state": row.get("state", {"consecutiveErrors": 0}),
            "metadata": row.get("metadata", {}),
            "activeRun": row.get("active_run"),
            "pendingTrigger": row.get("pending_trigger"),
        }
    )


class CronJobStore:
    """Persists cron jobs to the conversation-history Supabase instance.

    Uses the synchronous ``supabase-py`` client pointed at
    ``CORE_AUTOMATION_SUPABASE_URL`` / ``CORE_AUTOMATION_SUPABASE_API_KEY``
    — the same instance that stores session data.  The table name is configured
    via ``settings.CRON_JOBS_TABLE`` (default ``"cron_jobs"``).
    """

    def __init__(self) -> None:
        if not settings.CORE_AUTOMATION_SUPABASE_API_KEY:
            raise ValueError(
                "CORE_AUTOMATION_SUPABASE_API_KEY is required for the cron job store but is not set."
            )
        self._client: Client = create_patched_client(
            settings.CORE_AUTOMATION_SUPABASE_URL,
            settings.CORE_AUTOMATION_SUPABASE_API_KEY,
        )
        self._table = settings.CRON_JOBS_TABLE
        self._verify_table()

    def _verify_table(self) -> None:
        """Assert the cron_jobs table exists, is reachable, and is not silently blocked by RLS.

        A zero-row SELECT cannot distinguish between "table is empty" and "RLS
        hides all rows for this key role".  Instead we attempt a real SELECT
        (without LIMIT 0) and treat a successful response — even an empty list
        — as proof that access is permitted.  We only check the HTTP-level
        result; if Supabase returns a 200 with an empty list the key has at
        least SELECT permission.

        A Supabase table with RLS enabled and NO matching policy for the caller's
        role returns a 200 with an empty list for SELECT, but silently ignores
        INSERT/UPDATE/DELETE.  To surface this early we perform a tiny write-
        probe by attempting an UPSERT of a sentinel row and then deleting it.
        Any permission error here means the key lacks write access.
        """
        import uuid as _uuid

        sentinel_id = f"__verify__{_uuid.uuid4()}"
        try:
            # Basic reachability check — will throw if the table doesn't exist
            _execute_with_retry(
                self._client.table(self._table).select("id").limit(1).execute,
                "verify_table:select",
            )
        except Exception as exc:
            raise RuntimeError(
                f"Supabase table '{self._table}' is not accessible "
                f"(CORE_AUTOMATION_SUPABASE_URL={settings.CORE_AUTOMATION_SUPABASE_URL!r}). "
                "Apply the SQL migration first:\n"
                "  scripts/supabase/cron_jobs.sql\n"
                f"Original error: {exc}"
            ) from exc

        # Write-probe: confirm the key role has INSERT+DELETE permission.
        # If RLS is enabled but only allows service_role and we are using the
        # anon key, this INSERT will return 0 affected rows (silently ignored).
        try:
            probe_row = {
                "id": sentinel_id,
                "agent_id": "__verify__",
                "name": "__verify__",
                "enabled": False,
                "created_at_ms": 0,
                "updated_at_ms": 0,
                "schedule": {"expr": "* * * * *", "tz": "UTC"},
                "payload": {"message": "__verify__", "timeoutSeconds": 1},
            }
            insert_resp = _execute_with_retry(
                self._client.table(self._table).upsert(probe_row).execute,
                "verify_table:upsert",
            )
            inserted = insert_resp.data or []
            if not inserted:
                raise RuntimeError(
                    f"Supabase table '{self._table}' is reachable but the API key does not have "
                    "write permission (RLS policy may be missing for the 'anon' role). "
                    "Run the updated migration in scripts/supabase/cron_jobs.sql to add the "
                    "'anon_full_access' RLS policy, or use a service-role key for "
                    "CORE_AUTOMATION_SUPABASE_API_KEY."
                )
            # Clean up the sentinel row
            _execute_with_retry(
                self._client.table(self._table).delete().eq("id", sentinel_id).execute,
                "verify_table:delete",
            )
        except RuntimeError:
            raise
        except Exception as exc:
            raise RuntimeError(
                f"Supabase table '{self._table}' write-probe failed: {exc}"
            ) from exc

    # ------------------------------------------------------------------
    # Job CRUD
    # ------------------------------------------------------------------

    def list_jobs(self, limit: int = 20, offset: int = 0) -> list[CronJob]:
        """Return up to *limit* jobs from the database, ordered by creation time (newest first)."""
        response = _execute_with_retry(
            self._client.table(self._table)
            .select("*")
            .order("created_at_ms", desc=True)
            .range(offset, offset + limit - 1)
            .execute,
            "list_jobs",
        )
        return [_row_to_job(row) for row in (response.data or [])]

    def list_all_jobs(self) -> list[CronJob]:
        """Return every job in the database, ordered by creation time (newest first).

        Paginates internally using ``list_jobs`` to avoid fetching an unbounded
        number of rows in a single request.  The page size is set to 1 000 which
        is well above the expected cardinality for this table; a second page
        fetch only occurs when the table exceeds that size.
        """
        PAGE_SIZE = 1000
        all_jobs: list[CronJob] = []
        offset = 0
        while True:
            page = self.list_jobs(limit=PAGE_SIZE, offset=offset)
            all_jobs.extend(page)
            if len(page) < PAGE_SIZE:
                break
            offset += PAGE_SIZE
        return all_jobs

    def get_job(self, job_id: str) -> CronJob | None:
        """Return a single job by ID, or None if not found."""
        response = _execute_with_retry(
            self._client.table(self._table).select("*").eq("id", job_id).execute,
            "get_job",
        )
        if not response.data:
            return None
        return _row_to_job(response.data[0])

    def save_job(self, job: CronJob) -> None:
        """Upsert a job (insert or replace by primary key)."""
        row = _job_to_row(job)
        _execute_with_retry(
            self._client.table(self._table).upsert(row).execute,
            "save_job",
        )
        logger.info("cron_store_save_job_id_name", id=job.id, name=job.name)

    def delete_job(self, job_id: str) -> bool:
        """Delete a job by ID. Returns True if the job existed."""
        existing = self.get_job(job_id)
        if existing is None:
            return False
        _execute_with_retry(
            self._client.table(self._table).delete().eq("id", job_id).execute,
            "delete_job",
        )
        logger.info("cron_store_delete_job_id", job_id=job_id)
        return True

    def update_job_state(self, job: CronJob) -> None:
        """Persist the mutable ``state`` field of an existing job."""
        # Use by_alias=True so the stored keys (camelCase) match the column default
        # '{"consecutiveErrors":0}' and round-trip correctly through _row_to_job.
        state_data = job.state.model_dump(by_alias=True, mode="json")
        _execute_with_retry(
            self._client.table(self._table)
            .update({"state": state_data})
            .eq("id", job.id)
            .execute,
            "update_job_state",
        )

    def update_active_run(self, job_id: str, checkpoint: dict[str, Any] | None) -> None:
        """Persist or clear the in-flight run checkpoint."""
        _execute_with_retry(
            self._client.table(self._table)
            .update({"active_run": checkpoint})
            .eq("id", job_id)
            .execute,
            "update_active_run",
        )

    def claim_interrupted(self, job_id: str) -> bool:
        """Atomically take an interrupted checkpoint. Returns True if this replica won."""
        job = self.get_job(job_id)
        if (
            job is None
            or job.active_run is None
            or job.active_run.status != "interrupted"
        ):
            return False
        dumped = job.active_run.model_dump(by_alias=True)
        dumped["status"] = "running"
        result = _execute_with_retry(
            self._client.table(self._table)
            .update({"active_run": dumped})
            .eq("id", job_id)
            .eq("active_run->>status", "interrupted")
            .execute,
            "claim_interrupted",
        )
        if not result.data:
            return False
        job.active_run.status = "running"
        return True

    def claim_pending_trigger(self, job_id: str) -> bool:
        """Atomically take a queued dashboard/API trigger. Returns True if this replica won."""
        job = self.get_job(job_id)
        if job is None or job.pending_trigger is None:
            return False
        result = _execute_with_retry(
            self._client.table(self._table)
            .update({"pending_trigger": None})
            .eq("id", job_id)
            .not_.is_("pending_trigger", "null")
            .execute,
            "claim_pending_trigger",
        )
        if not result.data:
            return False
        job.pending_trigger = None
        return True
