"""Proactive channel watch: relevance classification and orchestrator runs."""

from __future__ import annotations

import threading
from collections import OrderedDict
from typing import TYPE_CHECKING, Any

from src.logging import get_logger
from src.slack_proactive.classify import proactive_classify_from_api_payload

from ..auth_security import sign_auth_data
from ..settings import settings

if TYPE_CHECKING:
    from .event_handler import SlackEventHandler

logger = get_logger(__name__)

# Subtypes that should not trigger proactive classification.
_PROACTIVE_SUBTYPES_SKIP = frozenset(
    {
        "channel_join",
        "channel_leave",
        "channel_topic",
        "channel_purpose",
        "channel_archive",
        "channel_unarchive",
        "group_join",
        "group_leave",
        "pinned_item",
        "unpinned_item",
        "message_changed",
        "message_deleted",
        "bot_message",
    }
)

_DEDUPE_MAX = 2048


class ProactiveWatchState:
    """Bounded dedupe of processed Slack events (retry protection)."""

    def __init__(self) -> None:
        self._seen: OrderedDict[tuple[str, str], None] = OrderedDict()
        self._lock = threading.Lock()

    def mark_seen(self, channel_id: str, event_ts: str) -> bool:
        """Record event; return True if this is the first time we see it."""
        key = (channel_id, event_ts)
        with self._lock:
            if key in self._seen:
                return False
            self._seen[key] = None
            while len(self._seen) > _DEDUPE_MAX:
                self._seen.popitem(last=False)
            return True


def _message_mentions_bot(event: dict, bot_user_id: str | None) -> bool:
    if not bot_user_id:
        return False
    text = event.get("text") or ""
    return f"<@{bot_user_id}>" in text


def _reply_thread_ts(event: dict) -> str:
    """Thread timestamp for the orchestrator session and replies."""
    return event.get("thread_ts") or event.get("ts", "")


def _resolve_proactive_auth(
    handler: SlackEventHandler,
    user_id: str,
) -> dict[str, Any] | None:
    """Return signed auth context for an authorized user, or None (silent skip)."""
    if not handler.authorization_service:
        return None
    user_email = handler._get_user_email(user_id)
    if not user_email:
        logger.debug("proactive_skip_no_email", user_id=user_id)
        return None
    is_authorized, _reason, metadata = handler._check_authorization_with_timeout(
        user_email
    )
    if not is_authorized:
        logger.debug("proactive_skip_unauthorized", user_id=user_id)
        return None
    auth_data = {
        "allowed_agents": metadata.get("allowed_agents", []),
        "user_email": user_email,
        "access_level": metadata.get("access_level", "read"),
    }
    try:
        return sign_auth_data(auth_data)
    except ValueError as exc:
        logger.warning("proactive_auth_sign_failed", error=exc)
        return None


def process_proactive_message(
    handler: SlackEventHandler, event: dict, team_id: str = ""
) -> None:
    """Classify message and start the orchestrator when relevance passes the gate."""
    from .event_handler import NormalizedRequest, SurfaceType

    channel_id = event.get("channel", "")
    event_ts = event.get("ts", "")
    user_id = event.get("user") or ""
    if not channel_id or not event_ts or not user_id:
        return

    subtype = event.get("subtype")
    if subtype in _PROACTIVE_SUBTYPES_SKIP:
        return

    if _message_mentions_bot(event, handler.bot_user_id):
        logger.debug("proactive_skip_explicit_mention", channel_id=channel_id)
        return

    message_text = (event.get("text") or "").strip()
    if not message_text and not event.get("files"):
        return

    thread_ts = _reply_thread_ts(event)
    is_thread_reply = "thread_ts" in event

    with handler._active_runs_lock:
        if handler._active_runs.get(thread_ts) is not None:
            logger.debug("proactive_skip_active_run", thread_ts=thread_ts)
            return

    auth_data = _resolve_proactive_auth(handler, user_id)
    if auth_data is None:
        return

    raw = handler.adk_client.classify_proactive_message(
        message_text or "(non-text message)",
        is_thread_reply=is_thread_reply,
    )
    if not isinstance(raw, dict):
        return

    result = proactive_classify_from_api_payload(raw)

    threshold = settings.SLACK_PROACTIVE_CONFIDENCE_THRESHOLD
    if result.action == "ignore" or result.confidence < threshold:
        logger.debug(
            "proactive_ignore",
            action=result.action,
            confidence=result.confidence,
        )
        return

    request = NormalizedRequest(
        surface_type=SurfaceType.PROACTIVE_CHANNEL,
        channel_id=channel_id,
        thread_ts=thread_ts,
        user_id=user_id,
        team_id=team_id or event.get("team", ""),
        raw_text=message_text,
        normalized_query=message_text,
        auth_context=auth_data,
        is_thread=is_thread_reply,
        message_ts=event_ts,
    )
    logger.info(
        "proactive_orchestrator_run_started",
        channel_id=channel_id,
        thread_ts=thread_ts,
        action=result.action,
        confidence=result.confidence,
    )
    handler._execute_normalized_request(request, say=None)
