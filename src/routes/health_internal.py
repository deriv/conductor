"""Internal HTTP endpoint that runs post-deploy dependency health checks."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from src.auth.internal_token import request_has_valid_internal_token
from src.health.post_deploy import run_post_deploy_health_checks
from src.logging import get_logger
from src.middleware.rate_limiter import limiter

logger = get_logger(__name__)

router = APIRouter(tags=["health-internal"])


@router.post("/internal/health-check")
@limiter.limit("10/minute")
async def run_health_check(request: Request) -> JSONResponse:
    """Run post-deploy dependency probes and return a structured report.

    Checks Supabase, the browser server, and
    GitHub connectivity.  All probes run concurrently; individual failures
    are captured without short-circuiting the others.

    Requires a valid ``X-Internal-Service-Token`` header matching
    ``ADK_INTERNAL_SERVICE_TOKEN``.

    Returns:
        200 with ``{"overall": "ok", "checks": [...]}`` when all pass.
        200 with ``{"overall": "degraded", "checks": [...]}`` when any fail.
        403 when the internal token is missing or invalid.

    """
    if not request_has_valid_internal_token(request):
        return JSONResponse({"error": "Forbidden"}, status_code=403)

    logger.info("post_deploy_health_check_requested")
    # run_post_deploy_health_checks is synchronous (uses ThreadPoolExecutor
    # internally) — offload to a thread so we don't block the event loop.
    result = await asyncio.to_thread(run_post_deploy_health_checks)
    return JSONResponse(result)
