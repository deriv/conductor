"""Service for managing Slack thread status indicators."""

from slack_sdk import WebClient

from src.logging import get_logger

logger = get_logger(__name__)


class SlackStatusService:
    """Service for managing native Slack typing/status indicators.

    Uses the ``assistant_threads_setStatus`` SDK method (the typed wrapper
    around ``assistant.threads.setStatus``) instead of the low-level
    ``api_call`` helper.
    """

    def __init__(self, client: WebClient) -> None:
        """Initialize the service with a Slack ``WebClient``.

        Args:
            client: The Slack ``WebClient`` used to call the
                ``assistant.threads.setStatus`` API.

        Returns:
            None.

        """
        self.client = client

    def set_thread_status(self, channel_id: str, thread_ts: str, status: str) -> None:
        """Show a typing / status indicator on a Slack thread.

        Args:
            channel_id: The channel ID containing the thread.
            thread_ts: The thread timestamp.
            status: Status text (max 50 chars, auto-truncated).

        Returns:
            None. Failures are logged as warnings and do not raise.

        """
        MAX_STATUS_LENGTH = 50
        truncated_status = (
            status[:MAX_STATUS_LENGTH] if len(status) > MAX_STATUS_LENGTH else status
        )

        try:
            self.client.assistant_threads_setStatus(
                channel_id=channel_id,
                thread_ts=thread_ts,
                status=truncated_status,
            )
            logger.debug(
                "set_thread_status_for_channel_thread",
                channel_id=channel_id,
                thread_ts=thread_ts,
                status=status,
            )
        except Exception as e:
            logger.warning(
                f"Failed to set thread status for channel {channel_id}: {e}",
                exc_info=True,
            )

    def clear_thread_status(self, channel_id: str, thread_ts: str) -> None:
        """Clear the status indicator on a Slack thread.

        Sends an empty status string to remove the typing indicator.
        Slack also auto-clears the status when a message is posted.

        Args:
            channel_id: The channel ID containing the thread.
            thread_ts: The thread timestamp.

        Returns:
            None.

        """
        self.set_thread_status(channel_id, thread_ts, "")
