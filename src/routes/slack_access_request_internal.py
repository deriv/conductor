"""Internal HTTP API for Slack access-request approve/deny actions."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from src.access_request.service import grant_access_request, resolve_access_request
from src.auth.internal_token import request_has_valid_internal_token
from src.logging import get_logger
from src.middleware.rate_limiter import limiter

logger = get_logger(__name__)

router = APIRouter(tags=["slack-access-request-internal"])

_VALID_DECISIONS = ("approve", "deny")
_VALID_ERROR_STATUS_CODES = frozenset({400, 403, 404, 409, 502, 503})


class AccessRequestResolveBody(BaseModel):
    """Payload from the Slack bot when an approver clicks a button."""

    request_id: str = ""
    decision: str = ""
    actor_slack_id: str = ""
    approval_dm_channel_id: str = ""
    approval_message_ts: str = ""


class AccessRequestGrantBody(BaseModel):
    """Payload from the Slack bot when IAM clicks *Access granted*."""

    request_id: str = ""
    actor_slack_id: str = ""


@router.post("/internal/slack/access-request/grant")
@limiter.limit("60/minute")
async def slack_access_request_grant(
    request: Request,
    body: AccessRequestGrantBody,
) -> JSONResponse:
    """Mark a posted Conductor access request as granted and notify the requester.

    Requires ``X-Internal-Service-Token`` matching ``ADK_INTERNAL_SERVICE_TOKEN``.
    """
    if not request_has_valid_internal_token(request):
        return JSONResponse({"error": "Forbidden"}, status_code=403)

    if not body.request_id or not body.actor_slack_id:
        return JSONResponse(
            {"error": "request_id and actor_slack_id are required"},
            status_code=400,
        )

    try:
        result = await grant_access_request(
            request_id=body.request_id,
            actor_slack_id=body.actor_slack_id,
        )
    except Exception:
        logger.exception(
            "access_request_grant_unexpected_error",
            request_id=body.request_id,
        )
        return JSONResponse({"error": "internal error"}, status_code=500)

    if not result.get("ok"):
        raw_code = int(result.get("status_code", 400))
        status_code = raw_code if raw_code in _VALID_ERROR_STATUS_CODES else 400
        return JSONResponse(
            {"ok": False, "error": result.get("error", "failed")},
            status_code=status_code,
        )

    return JSONResponse(
        {
            "ok": True,
            "already_granted": result.get("already_granted", False),
            "status": result.get("status"),
        }
    )


@router.post("/internal/slack/access-request/resolve")
@limiter.limit("60/minute")
async def slack_access_request_resolve(
    request: Request,
    body: AccessRequestResolveBody,
) -> JSONResponse:
    """Approve or deny a pending Conductor access request.

    Requires ``X-Internal-Service-Token`` matching ``ADK_INTERNAL_SERVICE_TOKEN``.
    """
    if not request_has_valid_internal_token(request):
        return JSONResponse({"error": "Forbidden"}, status_code=403)

    if body.decision not in _VALID_DECISIONS:
        return JSONResponse(
            {"error": "decision must be 'approve' or 'deny'"},
            status_code=400,
        )
    if not body.request_id or not body.actor_slack_id:
        return JSONResponse(
            {"error": "request_id and actor_slack_id are required"},
            status_code=400,
        )

    try:
        result = await resolve_access_request(
            request_id=body.request_id,
            decision=body.decision,
            actor_slack_id=body.actor_slack_id,
        )
    except Exception:
        logger.exception(
            "access_request_resolve_unexpected_error",
            request_id=body.request_id,
        )
        return JSONResponse({"error": "internal error"}, status_code=500)

    if not result.get("ok"):
        raw_code = int(result.get("status_code", 400))
        status_code = raw_code if raw_code in _VALID_ERROR_STATUS_CODES else 400
        return JSONResponse(
            {"ok": False, "error": result.get("error", "failed")},
            status_code=status_code,
        )

    return JSONResponse(
        {
            "ok": True,
            "already_resolved": result.get("already_resolved", False),
            "status": result.get("status"),
            "channel_post_ts": result.get("channel_post_ts"),
        }
    )
