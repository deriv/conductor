"""Agent-callable tool functions for managing cron jobs.

These are plain Python functions that the slack_orchestrator (and any other
ADK agent) can call directly.  The store is lazy-initialised on first use so
the tools work even when ``init()`` has not been called (e.g. ADK dev server).
The scheduler is soft-optional: if it has not been wired up, jobs are still
persisted to Supabase and will be scheduled on the next full server restart.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from typing import TYPE_CHECKING

from src.config.settings import settings
from src.cron.models import (
    AgentTurnPayload,
    CronJob,
    CronSchedule,
    DeliveryChannel,
    DeliveryConfig,
    DeliveryMode,
    JobState,
    SessionTarget,
    WakeMode,
)
from src.logging import get_logger

if TYPE_CHECKING:
    from src.cron.scheduler import CronSchedulerService
    from src.cron.store import CronJobStore

logger = get_logger(__name__)

# Strong references to fire-and-forget background tasks created by run_cron_job.
# Without this the garbage collector may destroy a Task before it finishes because
# asyncio.create_task() only keeps a weak reference internally.
_background_tasks: set[asyncio.Task] = set()

_store: CronJobStore | None = None
_scheduler: CronSchedulerService | None = None


def init(store: CronJobStore, scheduler: CronSchedulerService | None) -> None:
    """Initialise the module-level singletons.

    Must be called once from ``adk_server.py`` before any tool function is invoked.
    ``scheduler`` may be ``None`` on API replicas; jobs persist to the store and
    the workers replica's resume loop schedules them.
    """
    global _store, _scheduler  # noqa: PLW0603
    _store = store
    _scheduler = scheduler


def _get_store() -> CronJobStore:
    """Return the store, auto-initialising from settings if ``init()`` was not called."""
    global _store  # noqa: PLW0603
    if _store is None:
        from src.cron.store import CronJobStore  # noqa: I001 — local import avoids circular dep at module load

        _store = CronJobStore()
    return _store


def _get_scheduler() -> CronSchedulerService | None:
    """Return the scheduler, or ``None`` if it has not been wired up yet.

    When ``None`` the job is persisted to Supabase but not added to the
    in-memory APScheduler instance.  The scheduler's ``start()`` method loads
    all enabled jobs from the store, so the job will fire correctly on the
    next full server restart.
    """
    return _scheduler


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _validate_agent_id(agent_id: str) -> str | None:
    """Return an error string if *agent_id* is not a registered cron agent, else None."""
    valid = set(settings.CRON_AGENT_MODULES.keys())
    if agent_id not in valid:
        return f"Invalid agent_id '{agent_id}'. Must be one of: {sorted(valid)}"
    return None


# ---------------------------------------------------------------------------
# Tool functions
# ---------------------------------------------------------------------------


def list_cron_jobs(page: int = 1) -> dict:
    """List scheduled cron jobs, newest first, with pagination.

    Returns a concise summary of each job (id, name, agent_id, schedule
    expression, enabled flag, and next/last run times).  Use ``search_cron_jobs``
    when the user names a specific job, or ``get_cron_job`` for full details.

    IMPORTANT — interpreting the returned fields:
    - ``enabled``: whether the job is CURRENTLY ACTIVE and will fire on its next
      scheduled time.  A job with ``enabled=false`` will NOT run again automatically,
      regardless of any other field.
    - ``lastStatus``: the outcome of the MOST RECENT completed run (``"ok"``,
      ``"error"``, or ``"timeout"``).  A ``lastStatus`` of ``"ok"`` only means the
      last run succeeded — it does NOT mean the job is enabled or will run again.
      A disabled job (``enabled=false``) can still show ``lastStatus="ok"`` from its
      last run before it was disabled.
    - ``nextRunAtMs``: the scheduled timestamp for the next automatic run.  This is
      ``null`` for disabled jobs (they have no next run).

    Always present both ``enabled`` status AND ``lastStatus`` when summarising a job
    to the user.  Never infer that a job is active solely from ``lastStatus="ok"``.

    Args:
        page: Page number to retrieve, starting at 1 (default: 1).

    Returns:
        A dict with a ``result`` key containing:
        - ``jobs``: list of job summary objects for this page.
        - ``page``: current page number.
        - ``pageSize``: maximum jobs per page.
        - ``hasMore``: true if additional pages exist.

    """
    page = max(1, page)
    page_size = settings.CRON_LIST_JOBS_PER_PAGE
    offset = (page - 1) * page_size
    store = _get_store()
    # Fetch one extra to detect whether a next page exists without a COUNT query.
    jobs = store.list_jobs(limit=page_size + 1, offset=offset)
    has_more = len(jobs) > page_size
    jobs = jobs[:page_size]
    summaries = [
        {
            "id": j.id,
            "name": j.name,
            "agentId": j.agent_id,
            "enabled": j.enabled,
            "scheduleExpr": j.schedule.expr,
            "scheduleTz": j.schedule.tz,
            "nextRunAtMs": j.state.next_run_at_ms,
            "lastRunAtMs": j.state.last_run_at_ms,
            "lastStatus": j.state.last_status,
        }
        for j in jobs
    ]
    return {
        "result": {
            "jobs": summaries,
            "page": page,
            "pageSize": page_size,
            "hasMore": has_more,
        }
    }


def search_cron_jobs(query: str) -> dict:
    """Search cron jobs by name or agent_id using a case-insensitive substring match.

    Use this when the user refers to a job by a partial name or agent rather than
    its UUID — e.g. "show me the web quality automation job" or "find jobs for the db agent".

    IMPORTANT — interpreting the returned fields:
    - ``enabled``: whether the job is CURRENTLY ACTIVE and will fire on its next
      scheduled time.  A job with ``enabled=false`` will NOT run again automatically.
    - ``lastStatus``: the outcome of the MOST RECENT completed run only.  ``"ok"``
      means the last run succeeded — it does NOT indicate the job is enabled or will
      run again.  Always check ``enabled`` to determine whether a job is active.

    Args:
        query: Substring to match against job ``name`` and ``agentId`` fields.

    Returns:
        A dict with a ``result`` key containing matching job summary objects
        (same shape as ``list_cron_jobs``), or an empty list when nothing matches.

    """
    store = _get_store()
    q = query.lower()
    matches = [
        j
        for j in store.list_all_jobs()
        if q in j.name.lower() or q in j.agent_id.lower()
    ]
    summaries = [
        {
            "id": j.id,
            "name": j.name,
            "agentId": j.agent_id,
            "enabled": j.enabled,
            "scheduleExpr": j.schedule.expr,
            "scheduleTz": j.schedule.tz,
            "nextRunAtMs": j.state.next_run_at_ms,
            "lastRunAtMs": j.state.last_run_at_ms,
            "lastStatus": j.state.last_status,
        }
        for j in matches
    ]
    return {"result": summaries}


def get_cron_job(job_id: str) -> dict:
    """Get the full details of a single cron job.

    Args:
        job_id: The UUID of the job to retrieve.

    Returns:
        A dict with a ``result`` key containing the full job record:

        - ``id`` (str): Job UUID.
        - ``agentId`` (str): The agent this job targets (e.g. ``"discovery_agent"``).
        - ``sessionKey`` (str | null): Session key used when ``sessionTarget="existing"``.
        - ``name`` (str): Human-readable job label.
        - ``enabled`` (bool): Whether the job is active and will fire on schedule.
        - ``createdAtMs`` (int): Creation timestamp in milliseconds since epoch.
        - ``updatedAtMs`` (int): Last-updated timestamp in milliseconds since epoch.
        - ``schedule`` (object):
            - ``kind`` (str): Always ``"cron"``.
            - ``expr`` (str): 5-field cron expression (e.g. ``"0 21 * * *"``).
            - ``tz`` (str): IANA timezone (e.g. ``"UTC"``).
        - ``sessionTarget`` (str): ``"isolated"`` (fresh session per run) or ``"existing"``.
        - ``wakeMode`` (str): ``"skip"`` or ``"now"`` (fire missed runs on startup).
        - ``payload`` (object):
            - ``kind`` (str): Always ``"agentTurn"``.
            - ``timeoutSeconds`` (int): Max seconds to wait for the agent response.
        - ``delivery`` (object):
            - ``mode`` (str): ``"silent"``, ``"announce"``, or ``"direct"``.
            - ``channel`` (str): ``"slack"`` or ``"none"``.
            - ``to`` (str | null): Slack channel ID when ``channel="slack"``.
        - ``state`` (object):
            - ``nextRunAtMs`` (int | null): Scheduled time for the next run; ``null`` when disabled.
            - ``lastRunAtMs`` (int | null): Timestamp of the most recent run.
            - ``lastStatus`` (str | null): Outcome of the most recent run — ``"ok"``, ``"error"``, or ``"timeout"``.
            - ``lastDurationMs`` (int | null): Wall-clock duration of the most recent run in milliseconds.
            - ``consecutiveErrors`` (int): Number of consecutive failed runs since the last success.
        - ``createdBy`` (str | null): User ID or email of the creator.
        - ``updatedBy`` (str | null): User ID or email of the last person to update the job.
        - ``prompt`` (str): Convenience alias for ``payload.message`` — the full instruction
          sent to the agent on each run. Use this field to read or present the job's prompt
          without navigating into the nested ``payload`` object.

        On failure: ``{"result": {"error": "<message>"}}`` when the job is not found.

    """
    store = _get_store()
    job = store.get_job(job_id)
    if job is None:
        return {"result": {"error": f"Job '{job_id}' not found."}}
    result = job.model_dump(by_alias=True, mode="json")
    # Hoist the message to a top-level ``prompt`` key and remove it from the
    # nested payload to avoid sending the same (potentially large) string twice.
    result["prompt"] = result["payload"].pop("message")
    return {"result": result}


def create_cron_job(
    agent_id: str,
    name: str,
    cron_expr: str,
    message: str,
    tz: str = "UTC",
    enabled: bool = True,
    session_target: str = "isolated",
    wake_mode: str = "skip",
    timeout_seconds: int = 300,
    session_key: str | None = None,
    delivery_channel: str = "none",
    delivery_mode: str = "silent",
    delivery_to: str | None = None,
    created_by: str | None = None,
    metadata: dict | None = None,
) -> dict:
    """Create and schedule a new cron job.

    Args:
        agent_id: The agent to run (e.g. ``"discovery_agent"``).
        name: A human-readable label for the job.
        cron_expr: Standard 5-field cron expression (e.g. ``"0 9 * * 1"`` for Mondays at 09:00).
        message: The message to send to the agent on each run.
        tz: IANA timezone for the cron expression (default ``"UTC"``).
        enabled: Whether the job is active immediately (default ``true``).
        session_target: ``"isolated"`` (fresh session per run) or ``"existing"`` (reuse sessionKey).
        wake_mode: ``"skip"`` (default) or ``"now"`` (fire missed runs on startup).
        timeout_seconds: Maximum seconds to wait for the agent response (default 300).
        session_key: Session key to reuse when ``session_target="existing"``.
        delivery_channel: Notification channel — ``"slack"`` or ``"none"`` (default).
        delivery_mode: ``"silent"`` (default), ``"announce"``, or ``"direct"``.
        delivery_to: Slack channel ID when ``delivery_channel="slack"``.
        created_by: User ID or email of the creator (for auditing).
        metadata: Arbitrary key/value bag for extensions. To make this job a
            member of the nightly bughunt fan-in summary, set
            ``{"bughuntBatch": "bughunt-nightly"}`` — see src/cron/bughunt_batch.py.

    Returns:
        The newly created job object.

    """
    store = _get_store()
    scheduler = _get_scheduler()
    now_ms = int(time.time() * 1000)

    # Validate agent_id up-front so the error is surfaced before any persistence.
    if err := _validate_agent_id(agent_id):
        return {"result": {"error": err}}

    # Auto-populate creator identity and thread from Slack authorization context
    try:
        from slack_orchestrator.callbacks import (  # noqa: I001
            get_thread_id_from_context,
            get_user_email_from_context,
        )

        if created_by is None:
            created_by = get_user_email_from_context()
        if session_key is None:
            session_key = get_thread_id_from_context()
    except ImportError:
        pass

    job = CronJob(
        id=str(uuid.uuid4()),
        agent_id=agent_id,
        name=name,
        enabled=enabled,
        created_at_ms=now_ms,
        updated_at_ms=now_ms,
        session_key=session_key,
        session_target=SessionTarget(session_target),
        wake_mode=WakeMode(wake_mode),
        schedule=CronSchedule(expr=cron_expr, tz=tz),
        payload=AgentTurnPayload(message=message, timeoutSeconds=timeout_seconds),
        delivery=DeliveryConfig(
            mode=DeliveryMode(delivery_mode),
            channel=DeliveryChannel(delivery_channel),
            to=delivery_to,
        ),
        state=JobState(),
        metadata=metadata or {},
        created_by=created_by,
        updated_by=created_by,
    )

    store.save_job(job)
    if scheduler is not None:
        scheduler.add_job(job)
    else:
        logger.warning(
            "cron_tools_create_cron_job_scheduler_not_running_job_persist", id=job.id
        )
    logger.info("cron_tools_create_cron_job_id_name", id=job.id, name=job.name)
    return {"result": job.model_dump(by_alias=True, mode="json")}


def update_cron_job(
    job_id: str,
    name: str | None = None,
    cron_expr: str | None = None,
    tz: str | None = None,
    message: str | None = None,
    timeout_seconds: int | None = None,
    enabled: bool | None = None,
    session_target: str | None = None,
    session_key: str | None = None,
    wake_mode: str | None = None,
    delivery_channel: str | None = None,
    delivery_mode: str | None = None,
    delivery_to: str | None = None,
    updated_by: str | None = None,
    metadata: dict | None = None,
) -> dict:
    """Update an existing cron job.

    Only the fields you supply are changed; omitted fields keep their current values.

    Args:
        job_id: The UUID of the job to update.
        name: New human-readable label.
        cron_expr: New 5-field cron expression.
        tz: New IANA timezone for the cron expression.
        message: New message to send to the agent on each run.
        timeout_seconds: New agent response timeout.
        enabled: Enable or disable the job.
        session_target: ``"isolated"`` or ``"existing"``.
        session_key: Session key to reuse when ``session_target="existing"``.
        wake_mode: ``"skip"`` or ``"now"``.
        delivery_channel: ``"slack"`` or ``"none"``.
        delivery_mode: ``"silent"``, ``"announce"``, or ``"direct"``.
        delivery_to: Slack channel ID.
        updated_by: User ID or email of the person making this change.
        metadata: Replaces the job's entire metadata bag when supplied (e.g.
            ``{"bughuntBatch": "bughunt-nightly"}`` to tag/untag batch membership).

    Returns:
        The updated job object, or a dict with an ``error`` key if not found.

    """
    store = _get_store()
    scheduler = _get_scheduler()

    # Auto-populate updater identity from Slack authorization context
    try:
        from slack_orchestrator.callbacks import get_user_email_from_context  # noqa: I001

        if updated_by is None:
            updated_by = get_user_email_from_context()
    except ImportError:
        pass

    job = store.get_job(job_id)
    if job is None:
        return {"result": {"error": f"Job '{job_id}' not found."}}

    schedule_changed = False

    if name is not None:
        job.name = name
    if cron_expr is not None or tz is not None:
        new_expr = cron_expr if cron_expr is not None else job.schedule.expr
        new_tz = tz if tz is not None else job.schedule.tz
        schedule_changed = new_expr != job.schedule.expr or new_tz != job.schedule.tz
        job.schedule = CronSchedule(expr=new_expr, tz=new_tz)
    if message is not None:
        job.payload = AgentTurnPayload(
            message=message,
            timeoutSeconds=timeout_seconds
            if timeout_seconds is not None
            else job.payload.timeout_seconds,
        )
    elif timeout_seconds is not None:
        job.payload = AgentTurnPayload(
            message=job.payload.message,
            timeoutSeconds=timeout_seconds,
        )
    if session_target is not None:
        job.session_target = SessionTarget(session_target)
    if session_key is not None:
        job.session_key = session_key
    if wake_mode is not None:
        job.wake_mode = WakeMode(wake_mode)
    if (
        delivery_mode is not None
        or delivery_channel is not None
        or delivery_to is not None
    ):
        job.delivery = DeliveryConfig(
            mode=DeliveryMode(delivery_mode) if delivery_mode else job.delivery.mode,
            channel=DeliveryChannel(delivery_channel)
            if delivery_channel
            else job.delivery.channel,
            to=delivery_to if delivery_to is not None else job.delivery.to,
        )
    if enabled is not None:
        job.enabled = enabled
    if metadata is not None:
        job.metadata = metadata
    # Only stamp updated_by when we have a concrete value so we never erase an
    # existing auditor with None (e.g. when called outside a Slack context).
    resolved_updated_by = updated_by  # may have been set from Slack context above
    if resolved_updated_by is not None:
        job.updated_by = resolved_updated_by

    job.updated_at_ms = int(time.time() * 1000)
    store.save_job(job)

    if schedule_changed or enabled is not None:
        if scheduler is not None:
            scheduler.update_job(job)
        else:
            logger.warning(
                "cron_tools_update_cron_job_scheduler_not_running_change_pers",
                id=job.id,
            )

    logger.info("cron_tools_update_cron_job_id", id=job.id)
    return {"result": job.model_dump(by_alias=True, mode="json")}


async def run_cron_job(job_id: str) -> dict:
    """Fire a cron job immediately, outside its normal schedule.

    Use this when the user wants to manually trigger a job right now
    without waiting for its next scheduled run time.  The job runs in the
    background; this tool returns as soon as the trigger is accepted.

    Args:
        job_id: The UUID of the job to run.

    Returns:
        A dict with ``message`` and ``job_id`` on success, or an ``error`` key
        if the job is not found, disabled, or the scheduler is not running.

    """
    store = _get_store()
    scheduler = _get_scheduler()

    job = store.get_job(job_id)
    if job is None:
        return {"result": {"error": f"Job '{job_id}' not found."}}
    if scheduler is None:
        return {
            "result": {
                "error": "Scheduler is not running — cannot trigger job. It will run on next server restart."
            }
        }

    task = asyncio.create_task(scheduler.trigger_job(job_id, force=True))
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)
    logger.info("cron_tools_run_cron_job_id_name", job_id=job_id, name=job.name)
    return {
        "result": {
            "message": f"Job '{job.name}' triggered successfully.",
            "job_id": job_id,
        }
    }


def delete_cron_job(job_id: str) -> dict:
    """Delete a cron job and stop its schedule.

    Args:
        job_id: The UUID of the job to delete.

    Returns:
        A dict with ``success: true`` or an ``error`` key if not found.

    """
    store = _get_store()
    scheduler = _get_scheduler()

    removed = store.delete_job(job_id)
    if not removed:
        return {"result": {"error": f"Job '{job_id}' not found."}}

    if scheduler is not None:
        scheduler.remove_job(job_id)
    else:
        logger.warning(
            "cron_tools_delete_cron_job_scheduler_not_running_job_removed",
            job_id=job_id,
        )
    logger.info("cron_tools_delete_cron_job_id", job_id=job_id)
    return {"result": {"success": True, "job_id": job_id}}
