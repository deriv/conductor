"""Slack handler keeps one streaming session across a resumed ADK stream."""

from unittest.mock import MagicMock, patch

import httpx
import pytest

from slack_app.handlers.event_handler import SlackEventHandler
from slack_app.settings import settings

BOT_ID = "UBOT123"
CHANNEL = "CCHANNEL"
THREAD_TS = "1111111111.000001"
USER_ID = "UUSER"


@pytest.fixture
def handler():
    """SlackEventHandler with all external dependencies mocked."""
    h = SlackEventHandler(
        message_service=MagicMock(),
        status_service=MagicMock(),
        adk_client=MagicMock(),
        authorization_service=None,
        bot_user_id=BOT_ID,
        authorization_timeout=5.0,
    )
    h.message_service.send_plan_block.return_value = "2222222222.000001"
    return h


def _sent_texts(handler: SlackEventHandler) -> list[str]:
    return [
        str(call.kwargs.get("text") or "")
        for call in handler.message_service.send_message.call_args_list
    ]


def _run(handler: SlackEventHandler, events: list[dict]) -> None:
    handler.adk_client.run_agent_stream.return_value = iter(events)
    with patch(
        "slack_app.handlers.event_handler._resolve_channel_name",
        return_value="test-channel",
    ):
        handler._process_query_async(
            "sync the two repos",
            THREAD_TS,
            CHANNEL,
            USER_ID,
        )


def test_resume_events_use_one_streaming_session(handler) -> None:
    """ADKClient resume is hidden in the same generator; handler opens one stream."""
    events = [
        {
            "content": {
                "role": "model",
                "parts": [{"text": "working", "thought": True}],
            }
        },
        {"content": {"role": "model", "parts": [{"text": "continued after deploy"}]}},
    ]
    _run(handler, events)

    assert handler.message_service.create_streaming_session.call_count == 1
    assert settings.REQUEST_ERROR_MESSAGE not in _sent_texts(handler)


def test_successful_stream_does_not_post_request_error(handler) -> None:
    """A completed stream (including a client-side resume) must not error the thread."""
    _run(
        handler,
        [{"content": {"role": "model", "parts": [{"text": "all good"}]}}],
    )
    assert settings.REQUEST_ERROR_MESSAGE not in _sent_texts(handler)


def test_exhausted_connection_error_still_posts_request_error(handler) -> None:
    """If ADKClient gives up, the existing Slack error copy is still shown."""
    handler.adk_client.run_agent_stream.side_effect = httpx.ReadError(
        "connection reset"
    )
    with patch(
        "slack_app.handlers.event_handler._resolve_channel_name",
        return_value="test-channel",
    ):
        handler._process_query_async(
            "sync the two repos",
            THREAD_TS,
            CHANNEL,
            USER_ID,
        )

    assert settings.REQUEST_ERROR_MESSAGE in _sent_texts(handler)
    assert handler.message_service.create_streaming_session.call_count == 1
