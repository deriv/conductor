"""Tests for bughunt batch fan-in helpers (pure logic — no live Supabase)."""

from __future__ import annotations

import time

from src.cron.bughunt_batch import (
    BATCH_METADATA_KEY,
    expected_members,
    format_summary_blocks,
)
from src.cron.models import (
    AgentTurnPayload,
    CronJob,
    CronSchedule,
)


def _make_job(
    job_id: str, *, enabled: bool = True, batch: str | None = "bughunt-nightly"
) -> CronJob:
    now_ms = int(time.time() * 1000)
    return CronJob(
        id=job_id,
        agentId="discovery_agent",
        name=job_id,
        enabled=enabled,
        createdAtMs=now_ms,
        updatedAtMs=now_ms,
        schedule=CronSchedule(expr="0 22 * * *", tz="UTC"),
        payload=AgentTurnPayload(message="run bughunt"),
        metadata={BATCH_METADATA_KEY: batch} if batch else {},
    )


class _FakeStore:
    def __init__(self, jobs: list[CronJob]) -> None:
        self._jobs = jobs

    def list_all_jobs(self) -> list[CronJob]:
        return self._jobs


def test_expected_members_filters_by_batch_tag_and_enabled() -> None:
    jobs = [
        _make_job("static"),
        _make_job("web"),
        _make_job("mobile", enabled=False),  # disabled — excluded
        _make_job("unrelated", batch="some-other-batch"),  # different batch — excluded
        _make_job("untagged", batch=None),  # no tag — excluded
    ]
    store = _FakeStore(jobs)

    members = expected_members(store, "bughunt-nightly")

    assert {j.id for j in members} == {"static", "web"}


def test_format_summary_blocks_reports_status_and_channel_links() -> None:
    members = {
        "static": {
            "channel_id": "C111",
            "channel_name": "bughunt_qa-agent_static_2026-07-30",
            "status": "ok",
        },
        "web": {
            "channel_id": "C222",
            "channel_name": "bughunt_qa-agent_web_2026-07-31",
            "status": "ok",
        },
        "mobile": {
            "channel_id": None,
            "channel_name": None,
            "status": "error",
        },
    }

    text, blocks = format_summary_blocks("bughunt-nightly", members)

    assert "2/3 jobs finished cleanly" in text
    assert "<#C111|bughunt_qa-agent_static_2026-07-30>" in text
    assert "<#C222|bughunt_qa-agent_web_2026-07-31>" in text
    assert "_no channel created_" in text
    assert blocks[0]["type"] == "section"
    # Different dates in the same summary are expected (jobs can straddle
    # midnight) — the formatter must not try to reconcile/hide that.
    assert "2026-07-30" in text and "2026-07-31" in text


if __name__ == "__main__":
    test_expected_members_filters_by_batch_tag_and_enabled()
    test_format_summary_blocks_reports_status_and_channel_links()
    print("ok")
