"""Handle @mentions of the bot in channels."""

from src.logging import get_logger

from ...deps import get_deps

logger = get_logger(__name__)


def handle_app_mention(
    event: dict, say, ack, set_status=None, context=None, body=None, **kwargs
) -> None:
    """Ack fast, drop Slack re-deliveries, then defer to the dispatch pool.

    Bolt only transmits the Socket Mode ack after this listener returns, so
    all slow I/O (reaction, typing status, mention resolution, Okta auth,
    Supabase persist, run submission) runs on the handler's dispatch pool —
    never on the Socket Mode worker thread. Slack re-delivers envelopes whose
    ack took >3 s; those duplicates share the envelope ``event_id`` and are
    dropped here, before dispatch.
    """
    ack()
    handler = get_deps().handler
    key = handler.event_dedupe_key(body, event)
    if not handler.mark_event_seen(key):
        logger.info("slack_duplicate_event_dropped", event_key=key)
        return
    team_id = (context or {}).get("team_id", "")
    handler.dispatch_async(
        handler.handle_app_mention,
        event,
        say,
        set_status=set_status,
        team_id=team_id,
    )
