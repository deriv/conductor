"""Orchestrator tool to submit an Conductor access request for approver review."""

from __future__ import annotations

from slack_orchestrator.callbacks import (
    get_access_level_from_context,
    get_channel_id_from_context,
    get_slack_user_id_from_context,
    get_thread_id_from_context,
    get_user_email_from_context,
    get_user_message_from_context,
)
from src.access_request.service import (
    create_conductor_access_request_record,
    proxy_requestee_allowed_in_conversation,
    resolve_access_requestee,
)
from src.logging import get_logger
from src.tools.authz import require_access
from src.tools.executor_client import run_sync

logger = get_logger(__name__)


@require_access(level="access_request")
def create_conductor_access_request(
    requestee: str,
    access_level: str,
    reason: str = "",
) -> str:
    """Submit an Conductor access request for approver review.

    Creates a pending request and DMs configured approvers with Approve/Deny
    buttons. After approval, Conductor posts to ``#announce_access_request`` and
    tags IAM — provisioning remains manual.

    Args:
        requestee: Person needing access — Slack ``<@U...>`` mention, Slack user
            ID, email, or display name. Use ``me`` or ``myself`` for self-request.
            When the user's message names someone else (``@mention``, email, or
            ``for @colleague`` / ``@colleague needs access`` phrasing), pass that
            person — not the sender.
        access_level: ``read`` for read-only Conductor access (``conductor read``)
            or ``write`` for full access (``conductor write``).
        reason: Optional business justification.

    Returns:
        Human-readable status for the user.

    """
    requester_slack_id = (get_slack_user_id_from_context() or "").strip()
    if not requester_slack_id:
        return (
            "Error: could not determine your Slack user ID. "
            "Please try again from a Slack conversation with Conductor."
        )

    conversation_text = (get_user_message_from_context() or "").strip()
    normalized = resolve_access_requestee(
        requestee,
        requester_slack_id=requester_slack_id,
        requester_email=get_user_email_from_context(),
        conversation_text=conversation_text,
    )

    if not normalized:
        return "Error: requestee is required (Slack @mention, email, or name)."

    if get_access_level_from_context() == "access_request":
        if not proxy_requestee_allowed_in_conversation(
            normalized,
            conversation_text,
            requester_slack_id=requester_slack_id,
            requester_email=get_user_email_from_context(),
        ):
            return (
                "Error: without Conductor access you may only request access for "
                "yourself, or for a colleague you @mention when requesting "
                "access (e.g. 'request access for <@U123>')."
            )

    try:
        req = run_sync(
            create_conductor_access_request_record(
                requester_slack_id=requester_slack_id,
                requestee=normalized,
                access_level=access_level,
                reason=reason,
                requester_channel_id=get_channel_id_from_context(),
                requester_thread_ts=get_thread_id_from_context(),
            )
        )
    except ValueError as exc:
        return f"Error: {exc}"
    except RuntimeError as exc:
        logger.warning("create_conductor_access_request_failed", error=str(exc))
        return f"Error: {exc}"

    return (
        f"Submitted Conductor access request for {req.requestee} "
        f"({req.access_level} access, id: `{req.id}`). "
        "Approvers have been notified. You will be updated when the request is "
        "approved or denied. After approval, it will be posted to "
        "#announce_access_request for IAM."
    )
