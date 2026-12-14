"""CronSchedulerService: manages scheduling of cron jobs using APScheduler."""

from __future__ import annotations

import asyncio
import concurrent.futures
import time
from typing import TYPE_CHECKING

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from src.cron.models import CronJob, WakeMode
from src.logging import get_logger

if TYPE_CHECKING:
    from src.cron.runner import CronJobRunner
    from src.cron.store import CronJobStore

logger = get_logger(__name__)

_SCHEDULER_JOB_ID_PREFIX = "cron_job:"

# Disable a job automatically after this many consecutive errors.
_MAX_CONSECUTIVE_ERRORS = 5

# New replica is Ready before old SIGTERM. Claim once at start misses runs the
# old pod has not released yet. Poll until they appear (CI already polls).
_RESUME_POLL_INTERVAL_S = 2.0


# Standard crontab day-of-week: 0/7=Sun ... 6=Sat. APScheduler's CronTrigger
# numbers weekdays from Monday=0 instead and from_crontab() does not translate
# this — see https://github.com/agronholm/apscheduler/issues/931 (fixed in the
# unreleased 4.x series, kept in 3.x for backwards compatibility). APScheduler's
# day *names* aren't ambiguous though, so rewriting digits as names sidesteps
# the mismatch instead of reimplementing either convention's numbering.
_STANDARD_WEEKDAY_NAMES = ("sun", "mon", "tue", "wed", "thu", "fri", "sat")


def _standard_to_apscheduler_dow(expr: str) -> str:
    """Rewrite a cron expression's numeric day-of-week tokens as day names.

    ``CronSchedule.expr`` is documented as a *standard* 5-field cron expression,
    so a digit like ``2`` means "Tuesday" — but passed straight into APScheduler's
    ``CronTrigger.from_crontab``, that same digit is silently interpreted as
    Wednesday (see module comment above). Converting to names avoids the mismatch
    entirely rather than reimplementing the numbering.

    ponytail: numeric step expressions (e.g. ``*/2``) have no name equivalent and
    are left untouched — no job in this system uses a day-of-week step today.

    Args:
        expr: A 5-field cron expression using standard day-of-week digits.

    Returns:
        The same expression with numeric day-of-week tokens rewritten as day
        names. Returned unchanged if it does not have exactly 5 whitespace-
        separated fields, so malformed input surfaces its own error from
        ``CronTrigger``.

    """
    fields = expr.split()
    if len(fields) != 5:
        return expr

    def _to_name(token: str) -> str:
        if token.isdecimal():
            val = int(token)
            if val > 7:
                return token  # out of range — let CronTrigger reject it
            return _STANDARD_WEEKDAY_NAMES[val % 7]
        lo, sep, hi = token.partition("-")
        if sep and lo.isdecimal() and hi.isdecimal():
            lo_val, hi_val = int(lo), int(hi)
            if lo_val > 7 or hi_val > 7:
                return token
            return f"{_STANDARD_WEEKDAY_NAMES[lo_val % 7]}-{_STANDARD_WEEKDAY_NAMES[hi_val % 7]}"
        return token

    fields[4] = ",".join(_to_name(token) for token in fields[4].split(","))
    return " ".join(fields)


class CronSchedulerService:
    """Wraps APScheduler's :class:`AsyncIOScheduler` to manage cron jobs.

    On :meth:`start`:

    * All enabled jobs are loaded from :class:`~src.cron.store.JobStore`.
    * Each job is scheduled according to its cron expression and timezone.
    * Jobs whose ``wakeMode`` is ``"now"`` and whose ``nextRunAtMs`` is in the
      past are scheduled to run immediately in the background (in addition to
      being scheduled normally) so startup is not blocked on long agent runs.

    The service exposes :meth:`add_job`, :meth:`update_job`, and
    :meth:`remove_job` so that the REST API can trigger dynamic changes at
    runtime without restarting the process.
    """

    def __init__(self, job_store: CronJobStore, runner: CronJobRunner) -> None:
        """Initialise the scheduler service.

        Args:
            job_store: Shared :class:`~src.cron.store.CronJobStore` instance.
            runner: Shared :class:`~src.cron.runner.CronJobRunner` instance.

        """
        self._store = job_store
        self._runner = runner
        self._scheduler = AsyncIOScheduler()
        self._loop: asyncio.AbstractEventLoop | None = None
        # Retain wake-now tasks started during :meth:`start` so they are not GC'd.
        self._wake_now_background_tasks: list[asyncio.Task[None]] = []
        self._stopped = False
        self._resume_task: asyncio.Task[None] | None = None

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def start(self) -> None:
        """Start the scheduler and register all persisted enabled jobs."""
        self._loop = asyncio.get_running_loop()
        self._stopped = False
        self._scheduler.start()
        jobs = self._store.list_all_jobs()
        await self._resume_interrupted(jobs)
        enabled_jobs = [j for j in jobs if j.enabled]
        for job in enabled_jobs:
            # Capture the stored next_run_at_ms *before* _schedule overwrites it
            # with the newly-computed future fire time.  _maybe_wake_now uses this
            # original value to decide whether a scheduled run was missed.
            stored_next_run_at_ms = job.state.next_run_at_ms
            self._schedule(job)
            await self._maybe_wake_now(job, stored_next_run_at_ms)
        self._resume_task = asyncio.create_task(self._resume_loop())
        logger.info("cron_scheduler_started_job_count", len=len(enabled_jobs))

    async def _resume_loop(self) -> None:
        """Keep claiming interrupted runs after the overlap window closes."""
        while not self._stopped:
            await asyncio.sleep(_RESUME_POLL_INTERVAL_S)
            if self._stopped:
                return
            try:
                jobs = self._store.list_all_jobs()
                await self._resume_interrupted(jobs)
                await self._fire_pending_triggers(jobs)
                self._schedule_new_store_jobs(jobs)
            except Exception:
                logger.exception("cron_scheduler_resume_loop_failed")

    async def _resume_interrupted(self, jobs: list[CronJob]) -> None:
        """Continue runs the previous replica released on SIGTERM."""
        for job in jobs:
            if job.active_run is None or job.active_run.status != "interrupted":
                continue
            running = self._runner._running_tasks.get(job.id)
            if running is not None and not running.done():
                continue
            if not self._store.claim_interrupted(job.id):
                continue
            job.active_run.status = "running"
            logger.info("cron_scheduler_resume_interrupted", job_id=job.id)
            task = asyncio.create_task(self._runner.run_job(job, resume=True))

            def _log_resume_exc(t: asyncio.Task[None], job_id: str = job.id) -> None:
                try:
                    t.result()
                except asyncio.CancelledError:
                    return
                except Exception:
                    logger.exception(
                        "cron_scheduler_resume_job_failed",
                        job_id=job_id,
                    )

            task.add_done_callback(_log_resume_exc)
            self._wake_now_background_tasks.append(task)

    async def _fire_pending_triggers(self, jobs: list[CronJob]) -> None:
        """Fire dashboard/API trigger requests once the job is not in flight."""
        for job in jobs:
            if job.pending_trigger is None:
                continue
            running = self._runner._running_tasks.get(job.id)
            if running is not None and not running.done():
                continue
            if job.active_run is not None and job.active_run.status in {
                "running",
                "interrupted",
            }:
                continue
            if not self._store.claim_pending_trigger(job.id):
                continue
            logger.info("cron_scheduler_pending_trigger_claimed", job_id=job.id)
            task = asyncio.create_task(self._runner.run_job(job))

            def _log_trigger_exc(t: asyncio.Task[None], job_id: str = job.id) -> None:
                try:
                    t.result()
                except asyncio.CancelledError:
                    return
                except Exception:
                    logger.exception(
                        "cron_scheduler_pending_trigger_failed",
                        job_id=job_id,
                    )

            task.add_done_callback(_log_trigger_exc)
            self._wake_now_background_tasks.append(task)

    def _schedule_new_store_jobs(self, jobs: list[CronJob]) -> None:
        """Pick up jobs persisted by API replicas that do not run APScheduler."""
        if not self._scheduler.running:
            return
        for job in jobs:
            if not job.enabled:
                continue
            apscheduler_id = _SCHEDULER_JOB_ID_PREFIX + job.id
            if self._scheduler.get_job(apscheduler_id) is None:
                self._schedule(job)
                logger.info("cron_scheduler_adopted_store_job", job_id=job.id)

    async def stop(self) -> None:
        """Stop firing new runs.

        Deliberately does *not* wait for runs already in flight — during a
        rolling deploy the terminating pod must stop competing with the new pod
        for cron fires immediately, before any lengthy wait. Call :meth:`drain`
        afterwards to give in-flight runs a chance to finish.
        """
        self._stopped = True
        task = self._resume_task
        self._resume_task = None
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        if self._scheduler.running:
            self._scheduler.shutdown(wait=False)
        logger.info("cron.scheduler.stopped")

    async def drain(self, timeout: float | None = None) -> int:
        """Release in-flight runs for the new replica, then wait for cancel.

        Production callers pass ``GRACEFUL_SHUTDOWN_TIMEOUT_SECONDS``.
        Interrupted runs are continued on the new replica, so this wait only
        needs to cover cancel, not the rest of the agent turn.

        Args:
            timeout: Seconds to wait. ``None`` waits with no bound (tests that
                need to assert a run actually finishes).

        Returns:
            The number of runs still unfinished when the wait expired.

        """
        await self._runner.interrupt_for_deploy()
        return await self._runner.wait_for_running_jobs(timeout)

    # ------------------------------------------------------------------
    # Dynamic job management (called from REST API handlers)
    # ------------------------------------------------------------------

    def add_job(self, job: CronJob) -> None:
        """Schedule a newly created (or re-enabled) job."""
        if job.enabled:
            self._schedule(job)
            logger.info(
                "cron_scheduler_add_job_id_expr", id=job.id, expr=job.schedule.expr
            )

    def update_job(self, job: CronJob) -> None:
        """Reschedule a job after its schedule or enabled state was changed."""
        apscheduler_id = _SCHEDULER_JOB_ID_PREFIX + job.id
        # Remove existing schedule if present
        if self._scheduler.get_job(apscheduler_id):
            self._scheduler.remove_job(apscheduler_id)
        if job.enabled:
            self._schedule(job)
            logger.info(
                "cron_scheduler_update_job_id_expr", id=job.id, expr=job.schedule.expr
            )
        else:
            logger.info("cron_scheduler_disabled_job_id", id=job.id)

    def remove_job(self, job_id: str) -> None:
        """Unschedule and remove a job."""
        apscheduler_id = _SCHEDULER_JOB_ID_PREFIX + job_id
        if self._scheduler.get_job(apscheduler_id):
            self._scheduler.remove_job(apscheduler_id)
            logger.info("cron_scheduler_remove_job_id", job_id=job_id)

    async def trigger_job(self, job_id: str, *, force: bool = False) -> None:
        """Fire a job immediately on demand, outside its normal schedule.

        Args:
            job_id: The ID of the job to trigger.
            force: When ``True``, run the job even if it is disabled.
                   Intended for manual on-demand triggering only.

        """
        await self._fire_async(job_id, force=force)

    def stop_job(self, job_id: str) -> bool:
        """Request cancellation of a currently-running job execution.

        Delegates to the runner: local task cancel plus durable stop intent.

        Args:
            job_id: The ID of the job to stop.

        Returns:
            ``True`` if a local task was cancelled or a durable stop was
            written, ``False`` otherwise.

        """
        return self._runner.stop_job(job_id)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _schedule(self, job: CronJob) -> None:
        """Add a job to the APScheduler with a CronTrigger and persist its next run time."""
        apscheduler_id = _SCHEDULER_JOB_ID_PREFIX + job.id
        trigger = CronTrigger.from_crontab(
            _standard_to_apscheduler_dow(job.schedule.expr), timezone=job.schedule.tz
        )

        # APScheduler 3.x does not natively await coroutines — register a plain sync
        # wrapper that schedules the coroutine onto the running event loop instead.
        def _sync_fire(job_id: str = job.id) -> None:
            loop = self._loop
            if loop is None or not loop.is_running():
                logger.error("cron_scheduler_no_event_loop_id", job_id=job_id)
                return
            future: concurrent.futures.Future = asyncio.run_coroutine_threadsafe(
                self._fire_async(job_id), loop
            )

            def _on_done(f: concurrent.futures.Future) -> None:
                exc = f.exception()
                if exc is not None:
                    logger.error(
                        "cron_scheduler_fire_async_failed",
                        job_id=job_id,
                        error=str(exc),
                        exc_info=exc,
                    )

            future.add_done_callback(_on_done)

        apscheduler_job = self._scheduler.add_job(
            func=_sync_fire,
            trigger=trigger,
            id=apscheduler_id,
            name=job.name,
            replace_existing=True,
            misfire_grace_time=None,
        )
        # Persist the computed next run time so the UI can display it accurately.
        next_run = getattr(apscheduler_job, "next_run_time", None)
        if next_run is not None:
            job.state.next_run_at_ms = int(next_run.timestamp() * 1000)
            self._store.update_job_state(job)
        logger.info(
            f"cron.scheduler.schedule: id={job.id}"
            f" expr={job.schedule.expr} tz={job.schedule.tz}"
            f" next_run_at_ms={job.state.next_run_at_ms}"
        )

    async def _fire_async(self, job_id: str, *, force: bool = False) -> None:
        """Async body of the scheduler callback: run the job and update state.

        Args:
            job_id: The ID of the job to fire.
            force: When ``True``, bypass the enabled check so disabled jobs can
                   be run manually on demand.

        """
        job = self._store.get_job(job_id)
        if job is None:
            logger.warning("cron_scheduler_fire_job_not_found_id", job_id=job_id)
            return
        if not job.enabled and not force:
            logger.info("cron_scheduler_fire_skipped_disabled_id", job_id=job_id)
            return
        if job.active_run is not None and job.active_run.status in {
            "running",
            "interrupted",
        }:
            logger.info(
                "cron_scheduler_fire_skipped_in_flight",
                job_id=job_id,
                status=job.active_run.status,
            )
            return

        await self._runner.run_job(job)

        # Circuit-breaker: auto-disable the job after too many consecutive errors.
        # Check the refreshed state written by the runner rather than the return value.
        refreshed = self._store.get_job(job_id)
        if (
            refreshed is not None
            and (refreshed.state.consecutive_errors or 0) >= _MAX_CONSECUTIVE_ERRORS
        ):
            refreshed.enabled = False
            self._store.save_job(refreshed)
            self._scheduler.remove_job(_SCHEDULER_JOB_ID_PREFIX + job_id)
            logger.error(
                f"cron.scheduler.circuit_breaker: job disabled after "
                f"{_MAX_CONSECUTIVE_ERRORS} consecutive errors: id={job_id}"
            )
            return

        # Refresh next_run_at_ms from APScheduler after the run completes.
        apscheduler_id = _SCHEDULER_JOB_ID_PREFIX + job_id
        apscheduler_job = self._scheduler.get_job(apscheduler_id)
        if apscheduler_job is not None:
            next_run = getattr(apscheduler_job, "next_run_time", None)
            if next_run is not None:
                # Reload to avoid overwriting last_run_at_ms set by the runner.
                refreshed = self._store.get_job(job_id)
                if refreshed is not None:
                    refreshed.state.next_run_at_ms = int(next_run.timestamp() * 1000)
                    self._store.update_job_state(refreshed)

    async def _maybe_wake_now(
        self, job: CronJob, stored_next_run_at_ms: int | None
    ) -> None:
        """Schedule an immediate run if wakeMode=now and the last scheduled run was missed.

        The run is scheduled on the event loop (not awaited) so server startup is not
        blocked on long agent executions.

        Args:
            job: The job to potentially fire immediately.
            stored_next_run_at_ms: The ``nextRunAtMs`` value as it existed in the
                store *before* :meth:`_schedule` overwrote it with the next future
                fire time.  Using the pre-schedule value is what lets us detect a
                genuinely missed run.

        """
        if job.wake_mode != WakeMode.now:
            return
        if job.active_run is not None:
            return
        if stored_next_run_at_ms is not None and stored_next_run_at_ms < int(
            time.time() * 1000
        ):
            logger.info(
                "cron_scheduler_wake_now_id_missed_at_ms",
                id=job.id,
                stored_next_run_at_ms=stored_next_run_at_ms,
            )
            # Do not await: a missed wake can run for minutes and would block
            # lifespan/HTTP readiness until the agent finishes.
            task = asyncio.create_task(self._runner.run_job(job))

            def _log_wake_now_exc(t: asyncio.Task[None]) -> None:
                try:
                    t.result()
                except asyncio.CancelledError:
                    return
                except Exception:
                    logger.exception(
                        "cron_scheduler_wake_now_job_failed",
                        job_id=job.id,
                    )

            task.add_done_callback(_log_wake_now_exc)
            self._wake_now_background_tasks.append(task)
