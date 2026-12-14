"""A new user turn must replace a stale pin and CURRENT STATE.

Production symptom (long Slack thread): user says ``6.1/6.2 motion system``;
the agent answers the previous task (5.3) and then lists 6.1/6.2 as remaining.

The pin is the current instruction (replaced on a real new message; short
acks keep it). Restoring a stored overflow summary rewrites frozen
``## CURRENT STATE`` so a stale "next pending" cannot outrank the latest
message. ``_prepend_pinned_goal`` replaces a baked-in ORIGINAL USER TASK
instead of skipping when one is already present.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

from google.adk.models.llm_request import LlmRequest
from google.genai import types

from src.callbacks.context_manager import (
    _NEW_INSTRUCTION_STATE_MARKER,
    _PINNED_GOAL_KEY,
    _SUMMARY_COUNT_KEY,
    _SUMMARY_STATE_KEY,
    _apply_stored_summary,
    _ensure_pinned_goal,
    _extract_pinned_goal,
    _prepend_pinned_goal,
    _serialize_summary,
    make_handle_context_length,
)

_OLD_GOAL = (
    "Implement OpenSpec change wire-home-and-more-surfaces. "
    "Currently working task 5.3 stitch-rac on Home."
)
_NEW_INSTRUCTION = "6.1/6.2 motion system"
_STALE_SUMMARY_TEXT = (
    "[CONTEXT SUMMARY — completed history only. "
    "All steps listed below are ALREADY DONE. "
    "Do NOT redo any of them. "
    "Only act on what is marked as pending in CURRENT STATE, "
    "or on a new user instruction.]\n\n"
    "DONE: Implemented task 5.3 stitch-rac wiring.\n\n"
    "## CURRENT STATE\n"
    "* Last completed step: verifying task 5.3\n"
    "* Next pending step: Task 5.3 stitch-rac\n"
)


def _user(text: str) -> types.Content:
    return types.Content(role="user", parts=[types.Part(text=text)])


def _model(text: str) -> types.Content:
    return types.Content(role="model", parts=[types.Part(text=text)])


def _ctx(state: dict | None = None) -> SimpleNamespace:
    return SimpleNamespace(state=state or {}, agent_name="engineer_manager")


def _joined_text(contents: list[types.Content]) -> str:
    return "\n".join(
        (p.text or "")
        for c in contents
        for p in (c.parts or [])
        if getattr(p, "text", None)
    )


def test_extract_pinned_goal_sees_the_new_instruction() -> None:
    """On the first model call of a new turn the new text is at the tail."""
    contents = [
        _user("start with task 5.3"),
        _model("working on 5.3"),
        _user(_NEW_INSTRUCTION),
    ]
    assert _extract_pinned_goal(contents) == _NEW_INSTRUCTION  # nosec


def test_extract_pinned_goal_skips_function_response() -> None:
    """Tool-result text must not become the pinned instruction."""
    contents = [
        _user(_NEW_INSTRUCTION),
        _model("calling a tool"),
        types.Content(
            role="user",
            parts=[
                types.Part(
                    function_response=types.FunctionResponse(
                        name="read_file",
                        response={"content": "Next pending step: Task 5.3"},
                    )
                ),
                types.Part(text="Next pending step: Task 5.3 stitch-rac"),
            ],
        ),
    ]
    assert _extract_pinned_goal(contents) == _NEW_INSTRUCTION  # nosec


def test_ensure_pinned_goal_replaces_pin_with_new_instruction() -> None:
    """Same-change subtask (5.3 → 6.1) replaces the pin; no Flash classifier."""
    callback_context = _ctx({_PINNED_GOAL_KEY: _OLD_GOAL})
    contents = [_user("start with task 5.3"), _model("ok"), _user(_NEW_INSTRUCTION)]

    _ensure_pinned_goal(callback_context, contents, allow_goal_flash_llm=False)

    assert callback_context.state[_PINNED_GOAL_KEY] == _NEW_INSTRUCTION  # nosec


def test_ensure_pinned_goal_keeps_pin_on_continue() -> None:
    """Short acks must not replace the current instruction."""
    callback_context = _ctx({_PINNED_GOAL_KEY: _OLD_GOAL})
    contents = [_user("start with task 5.3"), _model("ok"), _user("continue")]

    _ensure_pinned_goal(callback_context, contents, allow_goal_flash_llm=False)

    assert callback_context.state[_PINNED_GOAL_KEY] == _OLD_GOAL  # nosec


def test_ensure_pinned_goal_strips_slack_author_tag() -> None:
    callback_context = _ctx({_PINNED_GOAL_KEY: _OLD_GOAL})
    contents = [
        _user("start with task 5.3"),
        _model("ok"),
        _user(f"[Slack message from Sample User]\n{_NEW_INSTRUCTION}"),
    ]

    _ensure_pinned_goal(callback_context, contents, allow_goal_flash_llm=False)

    assert callback_context.state[_PINNED_GOAL_KEY] == _NEW_INSTRUCTION  # nosec


def test_prepend_pinned_goal_replaces_baked_in_original_task() -> None:
    """A stored summary that already has ORIGINAL USER TASK must be re-spliced."""
    callback_context = _ctx({_PINNED_GOAL_KEY: _NEW_INSTRUCTION})
    summary = types.Content(
        role="user",
        parts=[
            types.Part(
                text=(
                    "[ORIGINAL USER TASK — do not discard or summarize this message]\n\n"
                    f"{_OLD_GOAL}\n\n"
                    f"{_STALE_SUMMARY_TEXT}"
                )
            )
        ],
    )

    result = _prepend_pinned_goal(callback_context, [summary])
    text = result[0].parts[0].text

    assert text.count("[ORIGINAL USER TASK") == 1  # nosec
    assert _NEW_INSTRUCTION in text  # nosec
    assert _OLD_GOAL not in text  # nosec
    assert text.find(_NEW_INSTRUCTION) < text.find("[CONTEXT SUMMARY")  # nosec


def test_stored_summary_rewrites_current_state_on_new_user_turn() -> None:
    """Under-budget restore drops frozen 'next pending' for a new instruction."""
    summary = types.Content(role="user", parts=[types.Part(text=_STALE_SUMMARY_TEXT)])
    prior = [
        _user("please do task 5.3"),
        _model("starting 5.3"),
        _user("continue"),
        _model("still on 5.3"),
    ]
    stored_count = len(prior)
    contents = [*prior, _user(_NEW_INSTRUCTION)]

    callback_context = _ctx(
        {
            _PINNED_GOAL_KEY: _OLD_GOAL,
            _SUMMARY_STATE_KEY: _serialize_summary([summary]),
            _SUMMARY_COUNT_KEY: stored_count,
        }
    )
    llm_request = LlmRequest(contents=list(contents))
    _ensure_pinned_goal(callback_context, contents, allow_goal_flash_llm=False)
    _apply_stored_summary(callback_context, llm_request)

    restored = _joined_text(llm_request.contents)
    assert callback_context.state[_PINNED_GOAL_KEY] == _NEW_INSTRUCTION  # nosec
    assert "Next pending step: Task 5.3" not in restored  # nosec
    assert _NEW_INSTRUCTION_STATE_MARKER in restored  # nosec
    assert "[ORIGINAL USER TASK" in restored  # nosec
    assert _NEW_INSTRUCTION in restored  # nosec
    assert _OLD_GOAL not in restored  # nosec


@patch("src.callbacks.context_manager._litellm_completion_content", return_value="")
def test_handle_context_length_ships_new_goal_and_rewritten_state(_mock_llm) -> None:
    """Full callback: pin and CURRENT STATE follow the latest instruction."""
    summary = types.Content(role="user", parts=[types.Part(text=_STALE_SUMMARY_TEXT)])
    prior = [_user("do 5.3"), _model("ok"), _user("keep going"), _model("on it")]
    contents = [*prior, _user(_NEW_INSTRUCTION)]

    callback_context = _ctx(
        {
            _PINNED_GOAL_KEY: _OLD_GOAL,
            _SUMMARY_STATE_KEY: _serialize_summary([summary]),
            _SUMMARY_COUNT_KEY: len(prior),
        }
    )
    llm_request = LlmRequest(contents=list(contents))
    # Stay under budget so the stored summary is restored, not rewritten.
    handle = make_handle_context_length(domain_hints="", max_context_tokens=1_000_000)
    handle(callback_context, llm_request)

    restored = _joined_text(llm_request.contents)
    assert callback_context.state[_PINNED_GOAL_KEY] == _NEW_INSTRUCTION  # nosec
    assert "[ORIGINAL USER TASK" in restored  # nosec
    assert _NEW_INSTRUCTION in restored  # nosec
    assert "Next pending step: Task 5.3" not in restored  # nosec
    assert _NEW_INSTRUCTION_STATE_MARKER in restored  # nosec
    assert _OLD_GOAL not in restored  # nosec
