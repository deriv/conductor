"""The Slack bot fails closed when no user authorization service is configured."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

from slack_app.handlers.event_handler import SlackEventHandler

BOT_ID = "UBOTNOAUTH"
CHANNEL = "CNOAUTH"
THREAD_TS = "1700000000.000001"
USER_ID = "UNOAUTHUSER"


def _handler() -> SlackEventHandler:
    return SlackEventHandler(
        message_service=MagicMock(),
        status_service=MagicMock(),
        adk_client=MagicMock(),
        authorization_service=None,
        bot_user_id=BOT_ID,
        authorization_timeout=5.0,
    )


def test_user_request_denied_without_authorization_service() -> None:
    handler = _handler()
    event = {
        "user": USER_ID,
        "channel": CHANNEL,
        "ts": THREAD_TS,
        "text": f"<@{BOT_ID}> run git push --force",
    }

    with patch("threading.Thread") as mock_thread:
        handler.handle_app_mention(event, say=MagicMock(), ack=MagicMock())

    mock_thread.assert_not_called()
    handler.adk_client.run_agent_stream.assert_not_called()
    sent = handler.message_service.send_message.call_args
    assert sent is not None  # nosec
    assert "authorization is not configured" in sent.kwargs["text"]  # nosec
    assert sent.kwargs["channel"] == CHANNEL  # nosec
