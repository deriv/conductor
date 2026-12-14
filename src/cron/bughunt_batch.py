"""Fan-in coordination for the nightly bughunt cron batch.

Each bughunt cron job calls :func:`record_completion` when it finishes. The
backing Supabase row (``bughunt_batch_progress``) is scratch state only — the
row is deleted (:func:`reset_batch`) as soon as the last expected member
reports in, so this is stateless from the app's point of view (no in-memory
or local-file state, survives restarts/redeploys) without accumulating a
permanent history table.

Batch membership is a metadata tag on the ``CronJob`` (`BATCH_METADATA_KEY`),
not a calendar date — the member jobs run overnight and can straddle UTC
midnight, so matching by date would incorrectly split one logical batch into
two. Tag a job by passing ``metadata={"bughuntBatch": "bughunt-nightly"}`` to
``create_cron_job``/``update_cron_job``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from src.config.settings import settings
from src.logging import get_logger
from src.supabase.client import create_patched_client

if TYPE_CHECKING:
    from src.cron.models import CronJob
    from src.cron.store import CronJobStore
    from supabase import Client

logger = get_logger(__name__)

BATCH_METADATA_KEY = "bughuntBatch"
DEFAULT_BATCH_ID = "bughunt-nightly"

_STATUS_EMOJI = {
    "ok": ":white_check_mark:",
    "error": ":x:",
    "timeout": ":alarm_clock:",
}

_client: Client | None = None


def _get_client() -> Client:
    global _client
    if _client is None:
        _client = create_patched_client(
            settings.CORE_AUTOMATION_SUPABASE_URL,
            settings.CORE_AUTOMATION_SUPABASE_API_KEY,
        )
    return _client


def expected_members(store: CronJobStore, batch_id: str) -> list[CronJob]:
    """Return every enabled job tagged as a member of *batch_id*.

    ponytail: recomputed from `list_all_jobs()` on every completion (O(n) over
    all cron jobs, not just the ~12 bughunt ones) instead of caching — the
    table is tiny and this only runs once per job finish, so a cache isn't
    worth the staleness risk if a job is added/removed mid-batch.
    """
    return [
        job
        for job in store.list_all_jobs()
        if job.enabled and job.metadata.get(BATCH_METADATA_KEY) == batch_id
    ]


def record_completion(
    store: CronJobStore,
    job: CronJob,
    *,
    channel_id: str | None,
    channel_name: str | None,
    status: str,
) -> tuple[bool, dict[str, Any]]:
    """Record *job*'s completion in its batch's shared scratch row.

    Returns ``(should_post, members)``. ``should_post`` is ``True`` for
    exactly the one caller whose completion filled the batch's last empty
    slot — Postgres row-locks the batch row during the upsert (see the
    ``bughunt_batch_progress`` migration under ``supabase/migrations/``), so
    this is race-safe even if two jobs finish at the same instant.

    Returns ``(False, {})`` if *job* isn't tagged into a batch, or if the
    batch currently has no other enabled members (nothing to fan in with).
    """
    batch_id = job.metadata.get(BATCH_METADATA_KEY)
    if not batch_id:
        return False, {}

    expected_count = len(expected_members(store, batch_id))
    if expected_count == 0:
        logger.warning(
            "bughunt_batch_no_expected_members", job_id=job.id, batch_id=batch_id
        )
        return False, {}

    response = (
        _get_client()
        .rpc(
            "bughunt_batch_record",
            {
                "p_batch_id": batch_id,
                "p_job_id": job.id,
                "p_channel_id": channel_id,
                "p_channel_name": channel_name,
                "p_status": status,
                "p_expected_count": expected_count,
            },
        )
        .execute()
    )
    row = (response.data or [{}])[0]
    return bool(row.get("should_post")), row.get("members") or {}


def reset_batch(batch_id: str) -> None:
    """Clear a batch's scratch row (after posting its summary, or to force-clear a stale one)."""
    _get_client().rpc("bughunt_batch_reset", {"p_batch_id": batch_id}).execute()


def format_summary_blocks(
    batch_id: str, members: dict[str, Any]
) -> tuple[str, list[dict[str, Any]]]:
    """Build the Slack summary text + Block Kit blocks for a completed batch."""
    ok_count = sum(1 for info in members.values() if info.get("status") == "ok")
    lines = [
        f":checkered_flag: *Bughunt Channel List* — `{batch_id}`",
        f"{ok_count}/{len(members)} jobs finished cleanly.",
        "",
    ]
    for job_id, info in sorted(members.items()):
        status = info.get("status", "unknown")
        emoji = _STATUS_EMOJI.get(status, ":grey_question:")
        channel_id = info.get("channel_id")
        channel_name = info.get("channel_name")
        if channel_id and channel_name:
            channel_text = f"<#{channel_id}|{channel_name}>"
        elif channel_name:
            channel_text = f"#{channel_name}"
        else:
            channel_text = "_no channel created_"
        lines.append(f"{emoji} `{job_id}` — {channel_text} ({status})")

    text = "\n".join(lines)
    blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": text}}]
    return text, blocks
