"""Internal HTTP API for Slack proactive message classification."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from src.auth.internal_token import request_has_valid_internal_token
from src.logging import get_logger
from src.middleware.rate_limiter import limiter
from src.slack_proactive.classify import classify_slack_message

logger = get_logger(__name__)

router = APIRouter(tags=["slack-proactive-internal"])


class ProactiveClassifyRequest(BaseModel):
    """Sanitized Slack message payload for classification."""

    message_text: str = ""
    is_thread_reply: bool = False


@router.post("/internal/slack/proactive-classify")
@limiter.limit("120/minute")
async def slack_proactive_classify(
    request: Request,
    body: ProactiveClassifyRequest,
) -> JSONResponse:
    """Classify whether a watched-channel message warrants an Conductor response.

    Requires ``X-Internal-Service-Token`` matching ``ADK_INTERNAL_SERVICE_TOKEN``.
    """
    if not request_has_valid_internal_token(request):
        return JSONResponse({"error": "Forbidden"}, status_code=403)

    text_len = len(body.message_text or "")
    logger.info(
        "proactive_classify_request",
        text_len=text_len,
        is_thread_reply=body.is_thread_reply,
    )

    result = classify_slack_message(
        body.message_text,
        is_thread_reply=body.is_thread_reply,
    )
    return JSONResponse(
        {
            "action": result.action,
            "confidence": result.confidence,
            "summary": result.summary,
            "user_visible_one_liner": result.user_visible_one_liner,
        }
    )
