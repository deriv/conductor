"""Handle channel and DM message events."""

from src.logging import get_logger

from ...deps import get_deps

logger = get_logger(__name__)


def handle_message(event: dict, say, ack, context=None, body=None, **kwargs) -> None:
    """Ack fast, drop Slack re-deliveries, then defer to the dispatch pool.

    The dispatch pool runs everything after the ack: Core Brain sync
    triggering, DM root-message handling (typing status, thread title, auth,
    run submission) and typing-indicator restoration. Slack re-delivers
    envelopes whose ack took >3 s; duplicates share the envelope
    ``event_id`` and are dropped here, before dispatch.
    """
    ack()
    handler = get_deps().handler
    key = handler.event_dedupe_key(body, event)
    if not handler.mark_event_seen(key):
        logger.info("slack_duplicate_event_dropped", event_key=key)
        return
    team_id = (context or {}).get("team_id", "")
    handler.dispatch_async(handler.handle_message, event, say, team_id=team_id)
