"""Internal HTTP hooks for Core Brain (Slack archive sync)."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from core_brain.listener import get_core_brain_listener
from src.auth.internal_token import request_has_valid_internal_token
from src.middleware.rate_limiter import limiter

router = APIRouter(tags=["core-brain-internal"])


@router.post("/internal/core-brain/slack-message-sync")
@limiter.limit("10/minute")
async def core_brain_slack_message_sync(request: Request) -> JSONResponse:
    """Notify the Core Brain listener to run a debounced archive sync.

    Requires ``X-Internal-Service-Token`` matching ``ADK_INTERNAL_SERVICE_TOKEN``
    (the Slack bot sends it). The middleware skips Cloudflare auth for this
    path, so this check is the only gate — it always applies, and the server
    refuses to start without the token configured.
    """
    if not request_has_valid_internal_token(request):
        return JSONResponse({"error": "Forbidden"}, status_code=403)

    listener = get_core_brain_listener()
    if listener is None or not listener.enabled:
        return JSONResponse(
            {"error": "core brain listener unavailable"},
            status_code=503,
        )
    listener.notify_slack_channel_activity()
    return JSONResponse({"ok": True, "scheduled": True})
