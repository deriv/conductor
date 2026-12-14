"""Internal HTTP API for Slack agent-response feedback persistence.

The Slack bot is a lightweight service that does not own a Supabase client, so it
delegates two operations to the ADK server (which holds the session service):

* ``/internal/slack/reply-stamp`` — links the agent's latest reply in a session
  to the Slack ``reply_ts`` so a later rating can target the exact row.
* ``/internal/slack/feedback`` — records a thumbs-up/down rating on the reply
  previously stamped with that ``reply_ts``.

Both write to the ``storage_messages`` table on the Conductor Supabase
instance via :class:`SupabaseSessionService`.
"""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from src.auth.internal_token import request_has_valid_internal_token
from src.logging import get_logger
from src.middleware.rate_limiter import limiter

logger = get_logger(__name__)

router = APIRouter(tags=["slack-feedback-internal"])

_VALID_RATINGS = ("good", "bad")


class SlackReplyStampRequest(BaseModel):
    """Correlation payload sent by the Slack bot after posting a reply."""

    app_name: str = ""
    user_id: str = ""
    session_id: str = ""
    reply_ts: str = ""


class SlackFeedbackRequest(BaseModel):
    """Feedback payload sent by the Slack bot when a rating button is clicked."""

    app_name: str = ""
    user_id: str = ""
    session_id: str = ""
    reply_ts: str = ""
    rating: str = ""


def _missing_identity(body: SlackReplyStampRequest | SlackFeedbackRequest) -> bool:
    return not (body.app_name and body.user_id and body.session_id and body.reply_ts)


@router.post("/internal/slack/reply-stamp")
@limiter.limit("240/minute")
async def slack_reply_stamp(
    request: Request,
    body: SlackReplyStampRequest,
) -> JSONResponse:
    """Stamp the Slack ``reply_ts`` onto the agent's latest reply message.

    Requires ``X-Internal-Service-Token`` matching ``ADK_INTERNAL_SERVICE_TOKEN``.
    """
    if not request_has_valid_internal_token(request):
        return JSONResponse({"error": "Forbidden"}, status_code=403)

    if _missing_identity(body):
        return JSONResponse(
            {"error": "app_name, user_id, session_id and reply_ts are required"},
            status_code=400,
        )

    from adk_server import get_session_service  # noqa: PLC0415 (avoid circular import)

    try:
        session_service = get_session_service()
    except ValueError:
        return JSONResponse(
            {"ok": False, "reason": "session service unavailable"},
            status_code=503,
        )

    stamped = await session_service.stamp_slack_reply(
        app_name=body.app_name,
        user_id=body.user_id,
        session_id=body.session_id,
        slack_message_ts=body.reply_ts,
    )
    logger.info(
        "slack_reply_stamped",
        app_name=body.app_name,
        session_id=body.session_id,
        reply_ts=body.reply_ts,
        stamped=stamped,
    )
    return JSONResponse({"ok": bool(stamped)})


@router.post("/internal/slack/feedback")
@limiter.limit("120/minute")
async def slack_feedback(
    request: Request,
    body: SlackFeedbackRequest,
) -> JSONResponse:
    """Persist a thumbs-up/down rating for a stamped agent reply.

    Writes to the ``feedback`` column of the ``storage_messages`` row linked to
    ``reply_ts`` (see :func:`slack_reply_stamp`).

    Requires ``X-Internal-Service-Token`` matching ``ADK_INTERNAL_SERVICE_TOKEN``.
    """
    if not request_has_valid_internal_token(request):
        return JSONResponse({"error": "Forbidden"}, status_code=403)

    if body.rating not in _VALID_RATINGS:
        return JSONResponse(
            {"error": "rating must be 'good' or 'bad'"},
            status_code=400,
        )
    if _missing_identity(body):
        return JSONResponse(
            {"error": "app_name, user_id, session_id and reply_ts are required"},
            status_code=400,
        )

    from adk_server import get_session_service  # noqa: PLC0415 (avoid circular import)

    try:
        session_service = get_session_service()
    except ValueError:
        return JSONResponse(
            {"ok": False, "reason": "session service unavailable"},
            status_code=503,
        )

    try:
        stored = await session_service.update_message_feedback(
            app_name=body.app_name,
            user_id=body.user_id,
            session_id=body.session_id,
            slack_message_ts=body.reply_ts,
            rating=body.rating,
        )
    except ValueError as exc:
        # Rating validation in the service layer diverged from _VALID_RATINGS.
        logger.warning(
            "slack_feedback_invalid_rating",
            rating=body.rating,
            error=str(exc),
        )
        return JSONResponse({"error": str(exc)}, status_code=400)
    except Exception:
        logger.exception(
            "slack_feedback_unexpected_error",
            app_name=body.app_name,
            session_id=body.session_id,
            reply_ts=body.reply_ts,
        )
        return JSONResponse({"error": "internal error"}, status_code=500)

    logger.info(
        "slack_feedback_persisted",
        app_name=body.app_name,
        session_id=body.session_id,
        reply_ts=body.reply_ts,
        rating=body.rating,
        stored=stored,
    )
    return JSONResponse({"ok": bool(stored)})
