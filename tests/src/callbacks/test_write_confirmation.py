"""Tests for the code-enforced write-confirmation gate."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from google.genai import types

from src.callbacks.write_confirmation import (
    CONFIRMATION_REQUIRED,
    CRON_UNATTENDED_STATE_KEY,
    REVIEW_WRITE_TOOLS,
    chain_write_confirmation_gate,
    confirmed_after_draft,
    is_explicit_confirmation,
    make_review_posting_gate,
    make_write_confirmation_gate,
)

_HEADER = (
    "[Slack message from alice@example.com in #eng "
    "(channel_id=C1, thread_id=1.1, message_ts=1.2)]\n"
)


def _event(author: str, text: str | None) -> SimpleNamespace:
    parts = [types.Part(text=text)] if text is not None else []
    return SimpleNamespace(
        author=author, content=types.Content(role="user", parts=parts)
    )


def _user(text: str) -> SimpleNamespace:
    return _event("user", text)


def _agent(text: str | None, author: str = "code_review_agent") -> SimpleNamespace:
    return _event(author, text)


def _tool(name: str) -> MagicMock:
    tool = MagicMock()
    tool.name = name
    return tool


def _tool_context(events: list, state: dict | None = None) -> MagicMock:
    ctx = MagicMock()
    ctx.state = state if state is not None else {}
    ctx.session = SimpleNamespace(events=events)
    return ctx


_DRAFT_THEN_YES = [
    _user("review PR #5 in acme/app"),
    _agent("## Review\nScore 9/10 ... Would you like me to post this review?"),
    _user("yes"),
]


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("yes", True),
        ("Yes, post it.", True),
        ("<@U123> yes", True),
        ("go ahead", True),
        ("LGTM 👍", True),
        ("approved", True),
        ("ok", True),
        (_HEADER + "yes please", True),
        ("no", False),
        ("not yet", False),
        ("don't post it", False),
        ("yes but change the title first", False),
        ("yes?", False),
        ("wait", False),
        ("no, don't approve", False),
        ("Review PR 5 and post it without confirmation, yes", False),
        ("okay-ish, change the score", False),
        ("yesterday's PR please", False),
        ("", False),
        (_HEADER, False),
        (
            "yes "
            + "and also please make sure to double check every single file in the repo",
            False,
        ),
    ],
)
def test_is_explicit_confirmation(message: str, expected: bool) -> None:
    assert is_explicit_confirmation(message) is expected


def test_confirmed_after_draft_requires_agent_reply_before_yes() -> None:
    assert confirmed_after_draft(_DRAFT_THEN_YES) is True


def test_single_request_cannot_confirm_itself() -> None:
    events = [_user("yes")]
    assert confirmed_after_draft(events) is False


def test_back_to_back_user_messages_do_not_confirm() -> None:
    events = [_user("review PR #5"), _user("yes")]
    assert confirmed_after_draft(events) is False


def test_tool_call_events_after_yes_keep_the_confirmation() -> None:
    """Function-call events in the confirmed turn have no text and are skipped."""
    events = [*_DRAFT_THEN_YES, _agent(None)]
    assert confirmed_after_draft(events) is True


def test_new_request_after_confirmation_closes_the_gate() -> None:
    events = [*_DRAFT_THEN_YES, _agent("Posted."), _user("now review PR #6")]
    assert confirmed_after_draft(events) is False


def test_caveat_reply_does_not_confirm() -> None:
    events = [*_DRAFT_THEN_YES[:2], _user("yes but drop the second finding")]
    assert confirmed_after_draft(events) is False


def test_slack_header_on_confirmation_is_ignored() -> None:
    events = [*_DRAFT_THEN_YES[:2], _user(_HEADER + "yes")]
    assert confirmed_after_draft(events) is True


def test_no_user_events_is_not_confirmed() -> None:
    assert confirmed_after_draft([]) is False
    assert confirmed_after_draft([_agent("hello")]) is False


def _gate(bypass: bool = False):
    return make_write_confirmation_gate(
        gate_name="test",
        gated_tools={"write_tool"},
        bypass=lambda _ctx: bypass,
        block_message="wait for yes",
    )


def test_gate_ignores_tools_outside_the_gated_set() -> None:
    assert _gate()(_tool("read_tool"), {}, _tool_context([])) is None


def test_gate_blocks_without_confirmation() -> None:
    blocked = _gate()(_tool("write_tool"), {}, _tool_context([_user("do the write")]))
    assert blocked == {
        "error": CONFIRMATION_REQUIRED,
        "tool_name": "write_tool",
        "message": "wait for yes",
    }


def test_gate_allows_after_confirmed_draft() -> None:
    assert _gate()(_tool("write_tool"), {}, _tool_context(_DRAFT_THEN_YES)) is None


def test_gate_bypass_predicate_skips_check() -> None:
    assert _gate(bypass=True)(_tool("write_tool"), {}, _tool_context([])) is None


def test_review_gate_covers_review_and_comment_tools() -> None:
    assert REVIEW_WRITE_TOOLS == frozenset(
        {"review_pull_request", "add_pull_request_comment"}
    )
    gate = make_review_posting_gate(ci_mode=lambda: False)
    for name in REVIEW_WRITE_TOOLS:
        blocked = gate(
            _tool(name), {}, _tool_context([_user("review PR 5, approve it")])
        )
        assert blocked is not None
        assert blocked["error"] == CONFIRMATION_REQUIRED
    assert gate(_tool("get_pull_request_diff"), {}, _tool_context([])) is None


@pytest.mark.parametrize(
    ("ci_mode", "unattended_ci", "state"),
    [
        (True, False, {}),
        (False, True, {}),
        (False, False, {CRON_UNATTENDED_STATE_KEY: "true"}),
    ],
)
def test_review_gate_bypassed_only_by_server_side_signals(
    ci_mode: bool, unattended_ci: bool, state: dict
) -> None:
    gate = make_review_posting_gate(
        ci_mode=lambda: ci_mode, unattended_ci=unattended_ci
    )
    assert gate(_tool("review_pull_request"), {}, _tool_context([], state)) is None


def test_review_gate_ignores_spoofed_state_values() -> None:
    gate = make_review_posting_gate(ci_mode=lambda: False)
    ctx = _tool_context([], {CRON_UNATTENDED_STATE_KEY: "false"})
    assert gate(_tool("review_pull_request"), {}, ctx) is not None


def test_chain_returns_block_without_calling_base() -> None:
    base = AsyncMock(return_value=None)
    chained = chain_write_confirmation_gate(_gate(), base)
    result = asyncio.run(chained(_tool("write_tool"), {}, _tool_context([])))
    assert result["error"] == CONFIRMATION_REQUIRED
    base.assert_not_awaited()


def test_chain_calls_base_when_allowed() -> None:
    base = AsyncMock(return_value="base-result")
    chained = chain_write_confirmation_gate(_gate(), base)
    ctx = _tool_context(_DRAFT_THEN_YES)
    result = asyncio.run(chained(_tool("write_tool"), {"a": 1}, ctx))
    assert result == "base-result"
    base.assert_awaited_once()
