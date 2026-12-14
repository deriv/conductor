"""Tests for the shutdown drain of in-flight cron runs.

A cron run is an asyncio task, not an HTTP connection, so uvicorn's
graceful-shutdown connection drain does not cover it: before this drain existed,
every in-flight run died mid-agent-turn the moment the event loop closed on
deploy. ``CronSchedulerService.stop`` deliberately does *not* wait (the
terminating pod must stop competing with the new one for cron fires
immediately); the wait lives in :meth:`CronSchedulerService.drain`.

The drain has no production-default unbounded wait: adk_server passes
``GRACEFUL_SHUTDOWN_TIMEOUT_SECONDS`` so in-flight cron cannot outlive the
HTTP SSE abort. ``wait_for_running_jobs``' ``timeout`` parameter is also used
in these tests to assert on the timed-out path without a real SIGKILL.
"""

from __future__ import annotations

import asyncio

import pytest

from src.cron.runner import CronJobRunner
from src.cron.scheduler import CronSchedulerService


class _FakeStore:
    """Minimal CronJobStore stand-in — the drain path never touches the store."""

    def list_all_jobs(self) -> list[object]:
        return []

    def get_job(self, job_id: str) -> object | None:
        return None

    def update_active_run(self, job_id: str, checkpoint: object) -> None:
        return None

    def claim_interrupted(self, job_id: str) -> bool:
        return False


def _make_runner() -> CronJobRunner:
    """Build a runner with no agents; tests drive ``_running_tasks`` directly."""
    return CronJobRunner(
        job_store=_FakeStore(),  # type: ignore[arg-type]
        session_service=object(),  # type: ignore[arg-type]
        agents={},
    )


@pytest.mark.asyncio
async def test_wait_returns_immediately_when_nothing_running() -> None:
    """An idle pod must not sit out an unbounded wait for nothing, on every deploy."""
    runner = _make_runner()

    pending = await runner.wait_for_running_jobs()

    assert pending == 0


@pytest.mark.asyncio
async def test_default_wait_is_unbounded() -> None:
    """The production default (no timeout argument) waits for the run to finish.

    Tests still use this path; production drain passes an explicit timeout.
    """
    runner = _make_runner()
    completed = False

    async def _job() -> None:
        nonlocal completed
        await asyncio.sleep(0.05)
        completed = True

    runner._running_tasks["job-1"] = asyncio.create_task(_job())

    pending = await runner.wait_for_running_jobs()

    assert pending == 0
    assert completed is True


@pytest.mark.asyncio
async def test_wait_is_bounded_when_a_timeout_is_given() -> None:
    """A run that outlasts an explicit timeout is reported, not waited on forever."""
    runner = _make_runner()
    task = asyncio.create_task(asyncio.sleep(30))
    runner._running_tasks["slow-job"] = task

    pending = await runner.wait_for_running_jobs(timeout=0.05)

    assert pending == 1
    assert not task.done()

    task.cancel()


@pytest.mark.asyncio
async def test_already_finished_runs_are_not_counted_as_pending() -> None:
    """Completed tasks linger in the registry only until their callback fires."""
    runner = _make_runner()
    done_task = asyncio.create_task(asyncio.sleep(0))
    await done_task
    runner._running_tasks["done-job"] = done_task

    pending = await runner.wait_for_running_jobs()

    assert pending == 0


@pytest.mark.asyncio
async def test_stop_does_not_wait_for_in_flight_runs() -> None:
    """``stop()`` must return promptly so other pollers can be stopped next.

    If ``stop()`` blocked on in-flight runs, the Core Brain and CI browser
    pollers on a terminating pod would keep double-polling for the whole wait.
    """
    runner = _make_runner()
    scheduler = CronSchedulerService(job_store=_FakeStore(), runner=runner)  # type: ignore[arg-type]
    task = asyncio.create_task(asyncio.sleep(30))
    runner._running_tasks["slow-job"] = task

    await asyncio.wait_for(scheduler.stop(), timeout=1.0)

    assert not task.done()

    task.cancel()


@pytest.mark.asyncio
async def test_stop_is_idempotent() -> None:
    """A second stop must not raise ``SchedulerNotRunningError``.

    The drain coordinator runs each hook once, but lifespan shutdown is a second
    entry point into the same teardown.
    """
    runner = _make_runner()
    scheduler = CronSchedulerService(job_store=_FakeStore(), runner=runner)  # type: ignore[arg-type]

    await scheduler.start()
    await scheduler.stop()
    await scheduler.stop()


@pytest.mark.asyncio
async def test_scheduler_drain_cancels_in_flight_runs() -> None:
    """Deploy drain must cancel so the new replica can continue, not wait forever."""
    runner = _make_runner()
    scheduler = CronSchedulerService(job_store=_FakeStore(), runner=runner)  # type: ignore[arg-type]
    started = asyncio.Event()

    async def _job() -> None:
        started.set()
        await asyncio.sleep(30)

    runner._running_tasks["job-1"] = asyncio.create_task(_job())
    await started.wait()

    pending = await scheduler.drain(timeout=1.0)

    assert pending == 0
    assert "job-1" not in runner._running_tasks or runner._running_tasks["job-1"].done()
