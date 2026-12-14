"""Handle Conductor access request Approve/Deny button actions."""

from __future__ import annotations

import json

from src.logging import get_logger

from ...deps import get_deps

logger = get_logger(__name__)

_DECISION_BY_ACTION = {
    "access_request_approve": "approve",
    "access_request_deny": "deny",
}

_GRANT_ACTION = "access_request_grant"

_FORBIDDEN_EPHEMERAL = "You are not authorized to approve or deny access requests."
_GRANT_FORBIDDEN_EPHEMERAL = (
    "You are not authorized to mark this access request as granted."
)
_ALREADY_RESOLVED_EPHEMERAL = (
    "This access request was already approved or denied by another approver."
)
_ALREADY_GRANTED_EPHEMERAL = "This access request was already marked as granted."


def _parse_meta(action: dict) -> dict:
    raw_value = action.get("value", "{}")
    try:
        return json.loads(raw_value)
    except (json.JSONDecodeError, TypeError):
        return {}


def handle_access_request_action(ack, body, client, **kwargs) -> None:
    """Forward approver decision to the ADK server and refresh the DM UI.

    ack() is called before the blocking ADK HTTP call (up to 30s). Slack requires
    ack within 3s; Bolt runs this handler in a thread pool, so the long HTTP call
    does not block the event loop or delay the ack.
    """
    ack()

    actions = body.get("actions", [])
    if not actions:
        return

    action = actions[0]
    action_id = action.get("action_id", "")
    if action_id == _GRANT_ACTION:
        _handle_grant_action(action, body, client)
        return

    decision = _DECISION_BY_ACTION.get(action_id)
    if not decision:
        return

    meta = _parse_meta(action)
    request_id = meta.get("request_id", "")
    actor_slack_id = body.get("user", {}).get("id", "")
    channel_id = body.get("channel", {}).get("id", "")
    message_ts = body.get("message", {}).get("ts", "")

    if not request_id or not actor_slack_id:
        logger.warning("access_request_action_missing_metadata", action_id=action_id)
        return

    deps = get_deps()
    try:
        result = deps.handler.adk_client.resolve_access_request(
            request_id=request_id,
            decision=decision,
            actor_slack_id=actor_slack_id,
            approval_dm_channel_id=channel_id,
            approval_message_ts=message_ts,
        )
    except Exception as exc:
        logger.warning("access_request_resolve_adk_failed", error=exc)
        return

    if result.get("error") == "forbidden" and channel_id and actor_slack_id:
        try:
            client.chat_postEphemeral(
                channel=channel_id,
                user=actor_slack_id,
                text=_FORBIDDEN_EPHEMERAL,
            )
        except Exception as exc:
            logger.warning("access_request_forbidden_ephemeral_failed", error=exc)

    if result.get("already_resolved") and channel_id and actor_slack_id:
        try:
            client.chat_postEphemeral(
                channel=channel_id,
                user=actor_slack_id,
                text=_ALREADY_RESOLVED_EPHEMERAL,
            )
        except Exception as exc:
            logger.warning(
                "access_request_already_resolved_ephemeral_failed", error=exc
            )

    logger.info(
        "access_request_action_handled",
        request_id=request_id,
        decision=decision,
        actor=actor_slack_id,
        ok=result.get("ok"),
        already_resolved=result.get("already_resolved"),
    )


def _handle_grant_action(action: dict, body: dict, client) -> None:
    meta = _parse_meta(action)
    request_id = meta.get("request_id", "")
    actor_slack_id = body.get("user", {}).get("id", "")
    channel_id = body.get("channel", {}).get("id", "")

    if not request_id or not actor_slack_id:
        logger.warning("access_request_grant_missing_metadata")
        return

    deps = get_deps()
    try:
        result = deps.handler.adk_client.grant_access_request(
            request_id=request_id,
            actor_slack_id=actor_slack_id,
        )
    except Exception as exc:
        logger.warning("access_request_grant_adk_failed", error=exc)
        return

    if result.get("error") == "forbidden" and channel_id and actor_slack_id:
        try:
            client.chat_postEphemeral(
                channel=channel_id,
                user=actor_slack_id,
                text=_GRANT_FORBIDDEN_EPHEMERAL,
            )
        except Exception as exc:
            logger.warning("access_request_grant_forbidden_ephemeral_failed", error=exc)

    if result.get("already_granted") and channel_id and actor_slack_id:
        try:
            client.chat_postEphemeral(
                channel=channel_id,
                user=actor_slack_id,
                text=_ALREADY_GRANTED_EPHEMERAL,
            )
        except Exception as exc:
            logger.warning("access_request_already_granted_ephemeral_failed", error=exc)

    logger.info(
        "access_request_grant_handled",
        request_id=request_id,
        actor=actor_slack_id,
        ok=result.get("ok"),
        already_granted=result.get("already_granted"),
    )
