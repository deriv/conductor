"""Tests that the live plan block shows progress during a run.

A run that spends minutes thinking and calling tools without emitting any model
text used to post nothing until it finished, leaving the thread empty apart from
the Stop button. Thinking and tool calls must both append steps to the plan
block while the run is still streaming.
"""

from unittest.mock import MagicMock, patch

import pytest

from slack_app.handlers.event_handler import SlackEventHandler

BOT_ID = "UBOT123"
CHANNEL = "CCHANNEL"
THREAD_TS = "1111111111.000001"
USER_ID = "UUSER"
PLAN_TS = "2222222222.000001"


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


def _thinking_event(text: str) -> dict:
    return {
        "content": {
            "role": "model",
            "parts": [{"text": text, "thought": True}],
        }
    }


def _published_plans(handler: SlackEventHandler) -> list[list[dict]]:
    """Every task list handed to Slack, in the order it was sent."""
    sent = handler.message_service.send_plan_block.call_args_list
    updated = handler.message_service.update_plan_block.call_args_list
    return [call.kwargs["plan_tasks"] for call in [*sent, *updated]]


def _titles(tasks: list[dict]) -> list[str]:
    return [task["title"] for task in tasks]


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


def test_tool_calls_appear_as_plan_steps(handler) -> None:
    """A tool-only run still produces a step-by-step plan block."""
    _run(
        handler,
        [
            _tool_event("read_file", {"path": "config.yaml"}),
            _tool_event("create_pr", {}),
        ],
    )

    first_plan = _published_plans(handler)[0]
    assert _titles(first_plan) == ["Reading a file..."]  # nosec B101

    final_plan = _published_plans(handler)[-1]
    assert _titles(final_plan) == [  # nosec B101
        "Reading a file...",
        "Creating a pull request...",
    ]


def test_plan_block_is_posted_before_the_run_finishes(handler) -> None:
    """The block must show up mid-run, not only once the agent replies."""
    published_midway: list[int] = []

    def _events():
        yield _tool_event("read_file", {"path": "config.yaml"})
        published_midway.append(len(_published_plans(handler)))
        yield _tool_event("run_tests", {})

    handler.adk_client.run_agent_stream.return_value = _events()
    with patch(
        "slack_app.handlers.event_handler._resolve_channel_name",
        return_value="test-channel",
    ):
        handler._process_query_async("sync the two repos", THREAD_TS, CHANNEL, USER_ID)

    assert published_midway == [1], (  # nosec B101
        "the first tool call must be published before the next event arrives"
    )


def test_thinking_appears_while_the_run_is_still_going(handler) -> None:
    """Reasoning must be published as it happens, not held back until the end."""
    _run(handler, [_thinking_event("Which repo holds the login page?")])

    first_plan = _published_plans(handler)[0]
    assert _titles(first_plan) == ["Thinking"]  # nosec B101


def test_thinking_bursts_are_appended_not_overwritten(handler) -> None:
    """Each burst keeps its place in the trail instead of replacing the last."""
    _run(
        handler,
        [
            _thinking_event("Which repo holds the login page?"),
            _tool_event("read_file", {"path": "AuthLayout.tsx"}),
            _thinking_event("The imports conflict between both branches."),
        ],
    )

    assert _titles(_published_plans(handler)[-1]) == [  # nosec B101
        "Thinking",
        "Reading a file...",
        "Thinking",
    ]


def test_agent_tool_calls_are_labelled_as_delegation(handler) -> None:
    """AgentTool invocations (single 'request' arg) keep their delegation wording."""
    _run(handler, [_tool_event("spec_agent", {"request": "write the spec"})])

    assert _titles(_published_plans(handler)[0]) == ["Delegating to Spec Agent"]  # nosec B101
