"""REST API routes for cron job management.

Routes are registered directly on the FastAPI ``app`` instance (matching the
existing project convention — no ``APIRouter`` is used). Call
:func:`register_cron_routes` from ``adk_server.py`` after the scheduler is
initialised.
"""

from __future__ import annotations

import time
import uuid
from typing import TYPE_CHECKING

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from src.auth import get_cloudflare_validator
from src.config.settings import settings
from src.cron.models import (
    AgentTurnPayload,
    CronJob,
    CronSchedule,
    DeliveryConfig,
    JobState,
    SessionTarget,
    WakeMode,
)
from src.logging import get_logger
from src.middleware.rate_limiter import limiter

if TYPE_CHECKING:
    from src.cron.scheduler import CronSchedulerService
    from src.cron.store import CronJobStore

logger = get_logger(__name__)


# ---------------------------------------------------------------------------
# Authorization helpers
# ---------------------------------------------------------------------------


async def _require_write_access(request: Request) -> None:
    """FastAPI dependency — rejects callers who are not in the write group.

    The ``AuthorizationMiddleware`` already validates the JWT and sets
    ``request.state.user_email``.  This dependency performs the additional
    step of confirming the caller is a member of ``OKTA_WRITE_GROUP``, which
    is required for any state-mutating cron operation.
    """
    user_email = getattr(request.state, "user_email", None)
    if not user_email:
        raise HTTPException(status_code=403, detail="Access denied.")

    if not settings.OKTA_WRITE_GROUP:
        # No write group configured — allow any authenticated user (dev mode)
        return

    cf_authorization = (
        request.headers.get("cf_authorization")
        or request.headers.get("CF_Authorization")
        or request.headers.get("cf-authorization")
    )
    if not cf_authorization and request.cookies:
        cf_authorization = request.cookies.get("CF_Authorization")

    if not cf_authorization:
        raise HTTPException(status_code=403, detail="Access denied.")

    try:
        auth_validator = get_cloudflare_validator()
        payload = auth_validator.decode_token_payload(cf_authorization)
        custom_claims = payload.get("custom", {})
        user_groups: list[str] = custom_claims.get("group", [])
    except Exception:
        raise HTTPException(status_code=403, detail="Access denied.")

    if settings.OKTA_WRITE_GROUP not in user_groups:
        logger.warning(
            "cron_write_access_denied_user_not_in",
            okta_write_group=settings.OKTA_WRITE_GROUP,
        )
        raise HTTPException(
            status_code=403,
            detail=(
                f"Access denied — write access requires membership in "
                f"'{settings.OKTA_WRITE_GROUP}'."
            ),
        )


# ---------------------------------------------------------------------------
# Request / Response bodies
# ---------------------------------------------------------------------------


class CreateJobRequest(BaseModel):
    """Body for POST /cron/jobs."""

    agent_id: str
    name: str
    schedule: CronSchedule
    payload: AgentTurnPayload
    session_key: str | None = None
    session_target: SessionTarget = SessionTarget.isolated
    wake_mode: WakeMode = WakeMode.skip
    delivery: DeliveryConfig = DeliveryConfig()
    enabled: bool = True


class UpdateJobRequest(BaseModel):
    """Body for PUT /cron/jobs/{job_id}.

    Only supplied fields are updated; omitted fields retain their current value.
    """

    name: str | None = None
    schedule: CronSchedule | None = None
    payload: AgentTurnPayload | None = None
    session_key: str | None = None
    session_target: SessionTarget | None = None
    wake_mode: WakeMode | None = None
    delivery: DeliveryConfig | None = None
    enabled: bool | None = None


# ---------------------------------------------------------------------------
# Route registration
# ---------------------------------------------------------------------------


def register_cron_routes(
    app: FastAPI,
    job_store: CronJobStore,
    scheduler: CronSchedulerService | None,
) -> None:
    """Register all ``/cron/*`` routes on *app*.

    Args:
        app: The FastAPI application instance.
        job_store: Shared :class:`~src.cron.store.CronJobStore` instance.
        scheduler: Shared :class:`~src.cron.scheduler.CronSchedulerService` instance,
            or ``None`` when the scheduler failed to initialise.  Jobs are still
            persisted to Supabase; they will be scheduled on the next full restart.

    """

    @app.get("/cron/jobs")
    @limiter.limit("60/minute")
    async def list_jobs(request: Request) -> JSONResponse:
        """Return all jobs."""
        jobs = job_store.list_jobs()
        return JSONResponse(
            content={
                "jobs": [j.model_dump(by_alias=True, exclude_none=False) for j in jobs]
            }
        )

    @app.post(
        "/cron/jobs", status_code=201, dependencies=[Depends(_require_write_access)]
    )
    @limiter.limit("20/minute")
    async def create_job(body: CreateJobRequest, request: Request) -> JSONResponse:
        """Create a new cron job and schedule it."""
        # Validate agent_id before persisting.
        valid_ids = set(settings.CRON_AGENT_MODULES.keys())
        if body.agent_id not in valid_ids:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid agent_id '{body.agent_id}'. Must be one of: {sorted(valid_ids)}",
            )
        user_email = getattr(request.state, "user_email", None)
        now_ms = int(time.time() * 1000)
        job = CronJob(
            id=str(uuid.uuid4()),
            agent_id=body.agent_id,
            name=body.name,
            session_key=body.session_key,
            schedule=body.schedule,
            payload=body.payload,
            session_target=body.session_target,
            wake_mode=body.wake_mode,
            delivery=body.delivery,
            enabled=body.enabled,
            created_at_ms=now_ms,
            updated_at_ms=now_ms,
            state=JobState(),
            created_by=user_email,
            updated_by=user_email,
        )
        job_store.save_job(job)
        if scheduler is not None:
            scheduler.add_job(job)
        else:
            logger.warning(
                "cron_routes_create_job_scheduler_not_running_job_persisted_b",
                id=job.id,
            )
        logger.info(
            "cron_routes_create_job_id_name_by",
            id=job.id,
            name=job.name,
            user_email=user_email,
        )
        return JSONResponse(
            status_code=201,
            content=job.model_dump(by_alias=True, exclude_none=False),
        )

    @app.get("/cron/jobs/{job_id}")
    @limiter.limit("60/minute")
    async def get_job(job_id: str, request: Request) -> JSONResponse:
        """Return a single job by ID."""
        job = job_store.get_job(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found")
        return JSONResponse(content=job.model_dump(by_alias=True, exclude_none=False))

    @app.put("/cron/jobs/{job_id}", dependencies=[Depends(_require_write_access)])
    @limiter.limit("20/minute")
    async def update_job(
        job_id: str, body: UpdateJobRequest, request: Request
    ) -> JSONResponse:
        """Update an existing job.  Only supplied fields are modified."""
        job = job_store.get_job(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found")

        schedule_changed = False

        if body.name is not None:
            job.name = body.name
        if body.schedule is not None:
            schedule_changed = (
                body.schedule.expr != job.schedule.expr
                or body.schedule.tz != job.schedule.tz
            )
            job.schedule = body.schedule
        if body.payload is not None:
            job.payload = body.payload
        if body.session_key is not None:
            job.session_key = body.session_key
        if body.session_target is not None:
            job.session_target = body.session_target
        if body.wake_mode is not None:
            job.wake_mode = body.wake_mode
        if body.delivery is not None:
            job.delivery = body.delivery
        if body.enabled is not None:
            job.enabled = body.enabled

        job.updated_at_ms = int(time.time() * 1000)
        # Only overwrite updated_by when there is an authenticated user — never
        # erase an existing auditor with None.
        user_email = getattr(request.state, "user_email", None)
        if user_email is not None:
            job.updated_by = user_email
        job_store.save_job(job)

        if schedule_changed or body.enabled is not None:
            if scheduler is not None:
                scheduler.update_job(job)
            else:
                logger.warning(
                    "cron_routes_update_job_scheduler_not_running_change_persiste",
                    id=job.id,
                )

        logger.info("cron_routes_update_job_id", id=job.id)
        return JSONResponse(content=job.model_dump(by_alias=True, exclude_none=False))

    @app.delete(
        "/cron/jobs/{job_id}",
        status_code=204,
        dependencies=[Depends(_require_write_access)],
    )
    @limiter.limit("10/minute")
    async def delete_job(job_id: str, request: Request) -> None:
        """Delete a job and remove it from the scheduler."""
        removed = job_store.delete_job(job_id)
        if not removed:
            raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found")
        if scheduler is not None:
            scheduler.remove_job(job_id)
        logger.info("cron_routes_delete_job_id", job_id=job_id)

    @app.post(
        "/cron/jobs/{job_id}/trigger",
        status_code=202,
        dependencies=[Depends(_require_write_access)],
    )
    @limiter.limit("10/minute")
    async def trigger_job(job_id: str, request: Request) -> JSONResponse:
        """Fire a job immediately on demand, outside its normal schedule.

        Returns 202 Accepted and runs the job asynchronously.  The job must
        be enabled and the scheduler must be running.
        """
        job = job_store.get_job(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found")
        if not job.enabled:
            raise HTTPException(status_code=409, detail=f"Job '{job_id}' is disabled")
        if scheduler is None:
            raise HTTPException(
                status_code=503,
                detail="Scheduler is not running — cannot trigger job",
            )
        import asyncio as _asyncio

        _asyncio.create_task(scheduler.trigger_job(job_id))
        logger.info("cron_routes_trigger_job_id", job_id=job_id)
        return JSONResponse(
            status_code=202,
            content={"message": f"Job '{job_id}' triggered", "job_id": job_id},
        )

    @app.post("/cron/jobs/{job_id}/stop", dependencies=[Depends(_require_write_access)])
    @limiter.limit("10/minute")
    async def stop_job(job_id: str, request: Request) -> JSONResponse:
        """Stop a currently-running job execution.

        Sends a cancellation signal to the active asyncio Task for this job,
        and persists stop intent when the run lives on another replica.
        Returns 200 if a local task was cancelled or a durable stop was
        written, 409 if the job is not in flight.  The job remains enabled
        and will fire again on its next scheduled time.
        """
        job = job_store.get_job(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found")
        if scheduler is None:
            raise HTTPException(
                status_code=503,
                detail="Scheduler is not running — cannot stop job",
            )
        stopped = scheduler.stop_job(job_id)
        if not stopped:
            raise HTTPException(
                status_code=409,
                detail=f"Job '{job_id}' is not currently running",
            )
        logger.info("cron_routes_stop_job_id", job_id=job_id)
        return JSONResponse(
            content={"message": f"Job '{job_id}' stop signal sent", "job_id": job_id},
        )
