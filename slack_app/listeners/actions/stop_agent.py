"""Handle the Stop Agent button action."""

from src.logging import get_logger

logger = get_logger(__name__)


def handle_stop_agent(ack, body, **kwargs) -> None:
    """Signal the active agent run to stop when a user clicks the Stop button."""
    ack()
    from ...deps import get_deps

    actions = body.get("actions", [])
    if actions:
        thread_ts = actions[0].get("value", "")
        stopped_by = body.get("user", {}).get("id", "")
        if thread_ts:
            get_deps().handler.handle_stop_action(thread_ts, stopped_by)
