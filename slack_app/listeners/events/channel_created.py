"""Auto-join channels created for bug hunts.

Scoped exception to the "bot never auto-joins channels" invariant
(see ``src/tools/slack_toolkit.py``): channels whose name starts with the
configured prefix (default ``bughunt_``) are auto-joined on creation so Conductor
is immediately available there, without granting any broader auto-join
behavior.
"""

from slack_sdk import WebClient

from src.config.settings import settings
from src.logging import get_logger

logger = get_logger(__name__)


def handle_channel_created(
    client: WebClient,
    event: dict,
    **kwargs,
) -> None:
    """Join newly created channels matching the configured autojoin prefix."""
    if not settings.SLACK_AUTOJOIN_ENABLED:
        return

    prefix = settings.SLACK_AUTOJOIN_CHANNEL_PREFIX
    if not prefix:
        return

    channel = event.get("channel") or {}
    channel_id = channel.get("id")
    channel_name = channel.get("name") or ""
    if not channel_id or not channel_name.startswith(prefix):
        return

    try:
        client.conversations_join(channel=channel_id)
        logger.info(
            "autojoined_channel",
            channel_id=channel_id,
            channel_name=channel_name,
        )
    except Exception as e:
        logger.exception(
            f"Failed to auto-join channel {channel_name} ({channel_id}): {e}"
        )
