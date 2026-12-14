"""Cron rolling-deploy continue: checkpoint, drain, no prompt replay, overlap skip."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
for _apscheduler_mod in [
    "apscheduler",
    "apscheduler.schedulers",
    "apscheduler.schedulers.asyncio",
    "apscheduler.triggers",
    "apscheduler.triggers.cron",
]:
    sys.modules.setdefault(_apscheduler_mod, MagicMock())

from src.cron.models import (  # noqa: E402
    ActiveRunCheckpoint,
    AgentTurnPayload,
    CronJob,
    CronSchedule,
    DeliveryChannel,
    DeliveryConfig,
    DeliveryMode,
    PendingTrigger,
)
from src.cron.runner import CronJobRunner  # noqa: E402
from src.cron.scheduler import CronSchedulerService  # noqa: E402
from src.resume import RESUME_CONTINUE_TEXT  # noqa: E402


def _make_job() -> CronJob:
    return CronJob(
        id="job-1",
        agentId="release_automation_agent",
        name="Daily",
        createdAtMs=1,
        updatedAtMs=1,
        schedule=CronSchedule(expr="0 9 * * *"),
        payload=AgentTurnPayload(message="ORIGINAL PROMPT"),
        delivery=DeliveryConfig(
            mode=DeliveryMode.silent,
            channel=DeliveryChannel.none,
        ),
    )


def _make_runner() -> CronJobRunner:
    runner = CronJobRunner(
        job_store=MagicMock(),
        session_service=MagicMock(),
        agents={"release_automation_agent": MagicMock()},
    )
    runner._session_service.get_session = AsyncMock(return_value=MagicMock())
    runner._session_service.create_session = AsyncMock()
    return runner


@pytest.mark.asyncio
async def test_started_job_writes_running_checkpoint() -> None:
    runner = _make_runner()
    job = _make_job()
    runner._stream_silent = AsyncMock()
    await runner.run_job(job)
    first = runner._store.update_active_run.call_args_list[0]
    assert first.args[0] == "job-1"
    checkpoint = first.args[1]
    assert checkpoint["status"] == "running"
    assert checkpoint["sessionId"].startswith("cron:job-1:")


@pytest.mark.asyncio
async def test_deploy_cancel_skips_footer_and_user_stop() -> None:
    runner = _make_runner()
    job = _make_job()
    runner._post_footer = AsyncMock()
    runner._store.get_job.side_effect = lambda _job_id: job
    blocked = asyncio.Event()

    async def _never(_job, _run_id, *, resume: bool = False) -> None:
        await blocked.wait()

    runner._stream_silent = _never
    task = asyncio.create_task(runner.run_job(job))
    for _ in range(50):
        if runner._running_tasks:
            break
        await asyncio.sleep(0.01)
    await runner.interrupt_for_deploy()
    await asyncio.wait_for(task, timeout=1.0)
    runner._post_footer.assert_not_called()
    statuses = [
        call.args[1]["status"]
        for call in runner._store.update_active_run.call_args_list
        if call.args[1] is not None
    ]
    assert "interrupted" in statuses


@pytest.mark.asyncio
async def test_continue_does_not_pass_original_payload() -> None:
    runner = _make_runner()
    job = _make_job()
    job.active_run = ActiveRunCheckpoint(
        runId="run-1",
        sessionId="sess-1",
        userId="cron:job-1",
        status="running",
    )
    captured: list[object] = []

    class _FakeAdkRunner:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        async def run_async(self, **kwargs: object):
            captured.append(kwargs["new_message"])
            if False:
                yield None

    runner._session_service.get_session = AsyncMock(return_value=MagicMock())
    with patch("src.cron.runner.Runner", _FakeAdkRunner):
        await runner.run_job(job, resume=True)

    assert captured
    texts = [p.text for p in captured[0].parts if getattr(p, "text", None)]
    assert texts == [RESUME_CONTINUE_TEXT]
    assert "ORIGINAL PROMPT" not in texts


@pytest.mark.asyncio
async def test_resume_without_session_history_fails_closed() -> None:
    runner = _make_runner()
    job = _make_job()
    job.active_run = ActiveRunCheckpoint(
        runId="run-1",
        sessionId="sess-1",
        userId="cron:job-1",
        status="interrupted",
    )
    runner._session_service.get_session = AsyncMock(return_value=None)
    await runner.run_job(job, resume=True)
    runner._session_service.create_session.assert_not_awaited()
    assert job.state.last_status == "error"


@pytest.mark.asyncio
async def test_overlap_does_not_start_a_second_run() -> None:
    runner = _make_runner()
    job = _make_job()
    job.active_run = ActiveRunCheckpoint(
        runId="run-1",
        sessionId="sess-1",
        userId="cron:job-1",
        status="running",
    )
    runner._stream_silent = AsyncMock()
    await runner.run_job(job)
    runner._stream_silent.assert_not_called()

    store = MagicMock()
    store.get_job.return_value = job
    scheduler = CronSchedulerService(job_store=store, runner=runner)
    await scheduler._fire_async("job-1")
    runner._stream_silent.assert_not_called()


@pytest.mark.asyncio
async def test_resume_claims_interrupted_released_after_start() -> None:
    """maxUnavailable: 0 — new replica starts before the old pod writes interrupted."""
    job = _make_job()
    job.active_run = ActiveRunCheckpoint(
        runId="run-1",
        sessionId="sess-1",
        userId="cron:job-1",
        status="running",
    )
    store = MagicMock()
    store.list_all_jobs.return_value = [job]
    store.claim_interrupted.return_value = True
    runner = _make_runner()
    runner.run_job = AsyncMock()
    scheduler = CronSchedulerService(job_store=store, runner=runner)
    scheduler._scheduler.start = MagicMock()
    scheduler._schedule = MagicMock()
    await scheduler.start()
    runner.run_job.assert_not_called()

    job.active_run.status = "interrupted"
    store.list_all_jobs.return_value = [job]
    await scheduler._resume_interrupted(store.list_all_jobs())
    await asyncio.sleep(0)

    runner.run_job.assert_called()
    assert runner.run_job.call_args.kwargs["resume"] is True
    await scheduler.stop()


def test_claim_interrupted_loses_if_row_already_taken() -> None:
    from src.cron.store import CronJobStore

    job = _make_job()
    job.active_run = ActiveRunCheckpoint(
        runId="run-1",
        sessionId="sess-1",
        userId="cron:job-1",
        status="interrupted",
    )
    store = CronJobStore.__new__(CronJobStore)
    store.get_job = MagicMock(return_value=job)
    store._table = "cron_jobs"
    store._client = MagicMock()
    eq1 = store._client.table.return_value.update.return_value.eq.return_value
    eq1.eq.return_value.execute.return_value = MagicMock(data=[])

    with patch(
        "src.cron.store._execute_with_retry",
        side_effect=lambda call, context="": call(),
    ):
        assert store.claim_interrupted("job-1") is False

    eq1.eq.assert_called_with("active_run->>status", "interrupted")
    assert job.active_run.status == "interrupted"


@pytest.mark.asyncio
async def test_stop_without_local_task_persists_intent() -> None:
    runner = _make_runner()
    job = _make_job()
    job.active_run = ActiveRunCheckpoint(
        runId="run-1",
        sessionId="sess-1",
        userId="cron:job-1",
        status="running",
    )
    runner._store.get_job.return_value = job
    assert runner.stop_job("job-1") is True
    checkpoint = runner._store.update_active_run.call_args.args[1]
    assert checkpoint["stopRequested"] is True
    assert job.active_run.stop_requested is True


@pytest.mark.asyncio
async def test_resume_skips_agent_when_stop_requested() -> None:
    runner = _make_runner()
    job = _make_job()
    job.active_run = ActiveRunCheckpoint(
        runId="run-1",
        sessionId="sess-1",
        userId="cron:job-1",
        status="interrupted",
        stopRequested=True,
    )
    runner._stream_silent = AsyncMock()
    runner._store.get_job.return_value = job
    await runner.run_job(job, resume=True)
    runner._stream_silent.assert_not_called()
    assert job.state.last_status == "error"


def test_write_active_run_preserves_stop_requested() -> None:
    runner = _make_runner()
    job = _make_job()
    job.active_run = ActiveRunCheckpoint(
        runId="run-1",
        sessionId="sess-1",
        userId="cron:job-1",
        status="running",
        stopRequested=True,
    )
    runner._store.get_job.return_value = job
    runner._write_active_run(
        job,
        run_id="run-1",
        user_id="cron:job-1",
        session_id="sess-1",
        status="running",
        thread_ts=None,
        stop_button_ts=None,
        plan_ts="plan.1",
    )
    checkpoint = runner._store.update_active_run.call_args.args[1]
    assert checkpoint["stopRequested"] is True
    assert checkpoint["planTs"] == "plan.1"


def test_claim_pending_trigger_loses_if_already_taken() -> None:
    from src.cron.store import CronJobStore

    job = _make_job()
    job.pending_trigger = PendingTrigger(requestedAtMs=1, requestedBy="a@example.com")
    store = CronJobStore.__new__(CronJobStore)
    store.get_job = MagicMock(return_value=job)
    store._table = "cron_jobs"
    store._client = MagicMock()
    not_is = (
        store._client.table.return_value.update.return_value.eq.return_value.not_.is_
    )
    not_is.return_value.execute.return_value = MagicMock(data=[])

    with patch(
        "src.cron.store._execute_with_retry",
        side_effect=lambda call, context="": call(),
    ):
        assert store.claim_pending_trigger("job-1") is False

    assert job.pending_trigger is not None


def test_claim_pending_trigger_wins() -> None:
    from src.cron.store import CronJobStore

    job = _make_job()
    job.pending_trigger = PendingTrigger(requestedAtMs=1, requestedBy="a@example.com")
    store = CronJobStore.__new__(CronJobStore)
    store.get_job = MagicMock(return_value=job)
    store._table = "cron_jobs"
    store._client = MagicMock()
    not_is = (
        store._client.table.return_value.update.return_value.eq.return_value.not_.is_
    )
    not_is.return_value.execute.return_value = MagicMock(data=[{"id": "job-1"}])

    with patch(
        "src.cron.store._execute_with_retry",
        side_effect=lambda call, context="": call(),
    ):
        assert store.claim_pending_trigger("job-1") is True

    assert job.pending_trigger is None


@pytest.mark.asyncio
async def test_scheduler_fires_pending_trigger_when_idle() -> None:
    job = _make_job()
    job.pending_trigger = PendingTrigger(requestedAtMs=1, requestedBy="a@example.com")
    store = MagicMock()
    store.claim_pending_trigger.return_value = True
    runner = _make_runner()
    runner.run_job = AsyncMock()
    scheduler = CronSchedulerService(job_store=store, runner=runner)
    await scheduler._fire_pending_triggers([job])
    await asyncio.sleep(0)
    runner.run_job.assert_called_once()
    store.claim_pending_trigger.assert_called_once_with("job-1")


@pytest.mark.asyncio
async def test_scheduler_skips_pending_trigger_while_in_flight() -> None:
    job = _make_job()
    job.pending_trigger = PendingTrigger(requestedAtMs=1)
    job.active_run = ActiveRunCheckpoint(
        runId="run-1",
        sessionId="sess-1",
        userId="cron:job-1",
        status="running",
    )
    store = MagicMock()
    runner = _make_runner()
    runner.run_job = AsyncMock()
    scheduler = CronSchedulerService(job_store=store, runner=runner)
    await scheduler._fire_pending_triggers([job])
    runner.run_job.assert_not_called()
    store.claim_pending_trigger.assert_not_called()
