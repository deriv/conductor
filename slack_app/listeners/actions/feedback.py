"""Handle agent-response feedback button actions.

The Slack bot is a lightweight service that does not own a Supabase client, so
feedback is persisted by POSTing to the ADK server's internal
``/internal/slack/feedback`` endpoint, which runs in the same process as the
session service and writes to the ``storage_messages`` table.
"""

import json

from src.logging import get_logger

from ...deps import get_deps

logger = get_logger(__name__)

# Positive / negative → DB column value mapping.
_RATING_MAP: dict[str, str] = {
    "positive": "good",
    "negative": "bad",
}

# In-thread follow-ups posted after a rating: tag the user (so they get notified)
# and either invite them to describe what went wrong or thank them. Mentioning the
# bot in their reply lets the agent pick the thread back up.
_NEGATIVE_FOLLOW_UP = (
    "<@{user_id}> sorry that response missed the mark. :pensive: "
    "What was wrong, or what did you expect? :thinking_face: "
    "Reply here (mention me) and I'll take another look. :mag:"
)
_POSITIVE_FOLLOW_UP = (
    "<@{user_id}> glad that helped, thanks for the feedback! :tada: :raised_hands: "
    "If there's anything else you need, just mention me. :rocket:"
)

# Rating -> in-thread follow-up template.
_FOLLOW_UP_BY_RATING: dict[str, str] = {
    "good": _POSITIVE_FOLLOW_UP,
    "bad": _NEGATIVE_FOLLOW_UP,
}

# Acknowledgement block shown after a rating is recorded — replaces the
# feedback buttons so users cannot submit the same rating twice.
_RECORDED_BLOCKS = [
    {
        "type": "context",
        "elements": [
            {
                "type": "mrkdwn",
                "text": "_Thanks, your feedback has been recorded._",
            }
        ],
    }
]


def handle_feedback(ack, body, **kwargs) -> None:
    """Persist agent-response feedback and replace the controls with a confirmation.

    Accepts both ``positive`` and ``negative`` ratings via the single
    ``feedback`` action registered on the ``context_actions`` block.

    The rating is mapped to ``"good"`` / ``"bad"`` and sent to the ADK server,
    which writes it to the ``feedback`` column of the ``storage_messages`` row
    linked to ``reply_ts`` (the session identity — app/user/session — and reply
    ts are embedded in the button metadata). Persistence is best-effort —
    failures are logged but never block the acknowledgement UI.
    """
    ack()

    actions = body.get("actions", [])
    if not actions:
        return

    action = actions[0]
    # Each button's ``value`` is a JSON object containing the rating and
    # correlation metadata, e.g. {"rating": "positive", "channel": "...", "reply_ts": "..."}.
    raw_value = action.get("value", "{}")
    try:
        meta = json.loads(raw_value)
    except (json.JSONDecodeError, TypeError):
        meta = {}

    # "positive" or "negative" from the button payload.
    raw_rating = meta.get("rating", "unknown")
    # Map to the DB-stored values "good" / "bad".
    db_rating = _RATING_MAP.get(raw_rating, "")

    user_id = body.get("user", {}).get("id", "unknown")
    channel_id = body.get("channel", {}).get("id", "") or meta.get("channel", "")
    thread_ts = meta.get("thread_ts", "")
    # ADK session identity for the rated reply (storage_messages correlation).
    # The interactive bot uses session_id == thread_ts; cron jobs carry an
    # explicit session_id (e.g. ``cron:<job>:<run>``), so prefer the metadata.
    app_name = meta.get("app_name", "")
    session_user_id = meta.get("session_user_id", "")
    session_id = meta.get("session_id", "") or thread_ts
    # ts of the feedback controls message (used to replace it with the ack notice).
    feedback_msg_ts = body.get("message", {}).get("ts", "")
    # ts of the agent reply — used to update the correct storage_messages row.
    reply_ts = meta.get("reply_ts", "")

    logger.info(
        "agent_feedback_received",
        rating=raw_rating,
        db_rating=db_rating,
        user_id=user_id,
        channel_id=channel_id,
        thread_ts=thread_ts,
        app_name=app_name,
        session_user_id=session_user_id,
        reply_ts=reply_ts,
        feedback_message_ts=feedback_msg_ts,
    )

    deps = get_deps()

    # Persist the rating via the ADK server when the session identity is known.
    if db_rating and app_name and session_user_id and session_id and reply_ts:
        try:
            deps.handler.adk_client.submit_feedback(
                app_name=app_name,
                user_id=session_user_id,
                session_id=session_id,
                reply_ts=reply_ts,
                rating=db_rating,
            )
        except Exception as exc:
            logger.warning("failed_to_submit_feedback_to_adk_server", error=exc)

    # Replace the feedback controls with a short "recorded" notice so users
    # cannot click the buttons again on the same response.
    if channel_id and feedback_msg_ts:
        try:
            deps.handler.message_service.update_message(
                channel=channel_id,
                ts=feedback_msg_ts,
                text="Feedback recorded.",
                blocks=_RECORDED_BLOCKS,
            )
        except Exception as exc:
            logger.warning("failed_to_update_feedback_message", error=exc)

    # Follow up in-thread: tag the user and either ask what went wrong (negative)
    # or thank them (positive). Mentioning the bot in their reply lets the agent
    # pick the thread back up.
    follow_up = _FOLLOW_UP_BY_RATING.get(db_rating)
    if follow_up and channel_id and thread_ts and user_id != "unknown":
        try:
            deps.handler.message_service.send_message(
                text=follow_up.format(user_id=user_id),
                channel=channel_id,
                thread_ts=thread_ts,
            )
        except Exception as exc:
            logger.warning("failed_to_post_feedback_follow_up", error=exc)
