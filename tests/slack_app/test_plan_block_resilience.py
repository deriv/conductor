"""Regression tests: plan-block (chat.update) failures must never abort a run.

Bug: users saw the run die mid-task with

    An unexpected error occurred: The request to the Slack API failed.
    (url: https://slack.com/api/chat.update)
    The server responded with: {'ok': False, 'error': 'Received a response in
    a non-JSON format: '}

Root cause: the SSE loop pushed a plan-block ``chat.update`` once per event,
unthrottled. Tool-call-heavy runs burst past Slack's per-channel rate limit
and Slack's edge answers such bursts with HTTP 200 and an *empty* body, which
slack_sdk reports as the "non-JSON format" error above. That SlackApiError
propagated out of the loop into the generic exception handler, which posted
UNEXPECTED_ERROR_MESSAGE and aborted a run whose actual work was fine.

Fixes under test:
1. ``SlackMessageService.send_plan_block`` / ``update_plan_block`` swallow
   Slack API failures (log + degrade) — the plan block is a progress nicety.
2. ``_publish_plan`` throttles in-place updates to one per interval per
   thread, while the first post and the final (forced) update always land.
"""

from unittest.mock import MagicMock, patch

import pytest
from slack_sdk.errors import SlackApiError

from slack_app.handlers.event_handler import SlackEventHandler
from slack_app.services.message_service import SlackMessageService

BOT_ID = "UBOT123"
CHANNEL = "CCHANNEL"
THREAD_TS = "1111111111.000001"
USER_ID = "UUSER"
PLAN_TS = "2222222222.000001"


def _non_json_error() -> SlackApiError:
    """The exact SlackApiError slack_sdk builds for an empty-body HTTP 200."""
    return SlackApiError(
        "The request to the Slack API failed. (url: https://slack.com/api/chat.update)",
        {"ok": False, "error": "Received a response in a non-JSON format: "},
    )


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
    h.message_service.send_plan_block.return_value = PLAN_TS
    return h


def _tool_event(name: str, args: dict) -> dict:
    return {
        "content": {
            "role": "model",
            "parts": [{"function_call": {"name": name, "args": args}}],
        }
    }


def _text_event(text: str) -> dict:
    return {"content": {"role": "model", "parts": [{"text": text}]}}


def _run(handler: SlackEventHandler, events: list[dict]) -> None:
    handler.adk_client.run_agent_stream.return_value = iter(events)
    with patch(
        "slack_app.handlers.event_handler._resolve_channel_name",
        return_value="test-channel",
    ):
        handler._process_query_async("fix the bug", THREAD_TS, CHANNEL, USER_ID)


def _unexpected_error_texts(handler: SlackEventHandler) -> list[str]:
    return [
        call.kwargs["text"]
        for call in handler.message_service.send_message.call_args_list
        if call.kwargs.get("text", "").startswith("An unexpected error occurred")
    ]


def test_plan_update_slack_error_does_not_abort_run(handler) -> None:
    """Every chat.update failing must not kill the run or scare the user."""
    handler.message_service.update_plan_block.side_effect = _non_json_error()

    _run(
        handler,
        [
            _tool_event("read_file", {"path": "config.yaml"}),
            _tool_event("edit_file", {"path": "config.yaml"}),
            _text_event("All fixed."),
        ],
    )

    # The streamed final reply was still delivered.
    session = handler.message_service.create_streaming_session.return_value
    assert session.stop.called  # nosec B101

    # No "An unexpected error occurred" message was posted to the thread.
    assert _unexpected_error_texts(handler) == []  # nosec B101


def test_plan_post_slack_error_does_not_abort_run(handler) -> None:
    """If the very first plan post fails, the run still completes."""
    handler.message_service.send_plan_block.side_effect = _non_json_error()

    _run(handler, [_tool_event("read_file", {"path": "a.py"}), _text_event("Done.")])

    session = handler.message_service.create_streaming_session.return_value
    assert session.stop.called  # nosec B101
    assert _unexpected_error_texts(handler) == []  # nosec B101


def test_plan_updates_are_throttled_but_final_update_lands(handler) -> None:
    """Rapid SSE events coalesce into few chat.update calls; the final one is
    always sent and carries the full accumulated task list."""
    _run(
        handler,
        [
            _tool_event("read_file", {"path": "a.py"}),
            _tool_event("edit_file", {"path": "a.py"}),
            _tool_event("run_tests", {}),
            _text_event("Done."),
        ],
    )

    updates = handler.message_service.update_plan_block.call_args_list
    # Four dirty events, but only the forced final update goes through.
    assert len(updates) == 1  # nosec B101
    final_call = updates[-1]
    assert final_call.kwargs["title"] == "Steps completed"  # nosec B101
    titles = [t["title"] for t in final_call.kwargs["plan_tasks"]]
    assert len(titles) >= 3  # all accumulated steps are present  # nosec B101


def test_service_update_plan_block_swallows_slack_errors() -> None:
    """Service-level isolation: a failing chat.update never raises."""
    client = MagicMock()
    client.chat_update.side_effect = _non_json_error()
    service = SlackMessageService(client=client)

    # Must not raise.
    service.update_plan_block(
        channel=CHANNEL,
        ts=PLAN_TS,
        plan_tasks=[{"task_id": "t1", "title": "Step", "status": "complete"}],
        title="Steps completed",
    )
    service.update_plan_block(channel=CHANNEL, ts=PLAN_TS, plan_tasks=[], title="Error")


def test_service_send_plan_block_returns_none_on_failure() -> None:
    """A failing chat.postMessage degrades to None instead of raising."""
    client = MagicMock()
    client.chat_postMessage.side_effect = _non_json_error()
    service = SlackMessageService(client=client)

    result = service.send_plan_block(
        channel=CHANNEL,
        thread_ts=THREAD_TS,
        plan_tasks=[{"task_id": "t1", "title": "Step", "status": "complete"}],
    )
    assert result is None  # nosec B101
