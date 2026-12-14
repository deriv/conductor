"""Regression test for the context-overflow summarization write path.

``_summarize_conversation_with_llm`` joins an LLM-written summary
(``role="user"``) to a verbatim tail of the last N raw messages, sliced by
fixed index with no regard for role or tool-call boundaries. If the matching
``function_call`` for a tool result falls inside the summarized portion, the
tail can start with an orphaned ``function_response`` — or simply with
another ``user``-role message right after the summary — either of which
Anthropic's API rejects with an HTTP 400 ("The request was invalid").

``_apply_stored_summary`` (used on later turns, restoring a previously saved
summary) already runs ``_merge_consecutive_tool_results`` /
``_enforce_alternating_roles`` / ``_strip_orphaned_tool_results`` to guard
against this. ``handle_context_length`` must run the same repair pipeline on
the very first summarization write, since that request is sent to the model
in the same turn — this test locks that in.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from google.adk.models.llm_request import LlmRequest
from google.genai import types

from src.callbacks.context_manager import (
    _PINNED_GOAL_KEY,
    _SUMMARY_STATE_KEY,
    _enforce_post_summarization_budget,
    _has_function_call_part,
    _has_function_response_part,
    _prepend_pinned_goal,
    _shrink_content_to_token_budget,
    _shrink_messages_to_budget,
    _shrink_part_to_budget,
    _strip_orphaned_tool_results,
    count_tokens,
    make_handle_context_length,
    make_handle_context_length_async,
)


def _make_callback_context(agent_name: str = "test_agent") -> SimpleNamespace:
    return SimpleNamespace(state={}, agent_name=agent_name)


def _contents_with_tool_call_split_by_summarization() -> list[types.Content]:
    """6 messages where the default 4-message tail starts with a tool result.

    to_summarize (indices 0-1) contains the function_call; the preserved tail
    (indices 2-5) starts with its matching function_response — orphaned once
    the call is summarized away.
    """
    return [
        types.Content(role="user", parts=[types.Part(text="start the task")]),
        types.Content(
            role="model",
            parts=[
                types.Part(
                    function_call=types.FunctionCall(id="call_1", name="foo", args={})
                )
            ],
        ),
        types.Content(
            role="user",
            parts=[
                types.Part(
                    function_response=types.FunctionResponse(
                        id="call_1", name="foo", response={"result": "done"}
                    )
                )
            ],
        ),
        types.Content(role="model", parts=[types.Part(text="next step")]),
        types.Content(role="user", parts=[types.Part(text="continue")]),
        types.Content(role="model", parts=[types.Part(text="done step")]),
    ]


@patch("src.callbacks.context_manager._litellm_completion_content")
def test_handle_context_length_repairs_orphaned_tool_result_on_first_write(
    mock_completion,
) -> None:
    mock_completion.return_value = "Called foo, got a result."

    # effective_limit = int(max_context_tokens * 0.9) == 0, so any non-empty
    # conversation is treated as overflowing and summarization always runs.
    handle_context_length = make_handle_context_length(
        domain_hints="", max_context_tokens=1
    )
    callback_context = _make_callback_context()
    llm_request = LlmRequest(contents=_contents_with_tool_call_split_by_summarization())

    handle_context_length(callback_context, llm_request)

    contents = list(llm_request.contents)
    assert contents, "summarization must not drop all content"

    # No dangling function_response without an immediately preceding
    # function_call — the exact shape Anthropic rejects with HTTP 400.
    for i, content in enumerate(contents):
        if _has_function_response_part(content):
            assert i > 0, "function_response cannot be the first message"
            assert _has_function_call_part(contents[i - 1]), (
                "orphaned function_response must have been converted to text "
                "by the repair pipeline"
            )

    # No two consecutive same-role messages (Claude requires strict
    # user/model alternation).
    for prev, cur in zip(contents, contents[1:]):
        prev_role = (prev.role or "user").lower()
        cur_role = (cur.role or "user").lower()
        assert prev_role != cur_role, (
            f"consecutive messages must alternate roles, got {prev_role!r} "
            f"followed by {cur_role!r}"
        )


def test_prepend_pinned_goal_does_not_create_same_role_adjacency() -> None:
    """A pinned goal must never land as a separate role="user" message.

    The summary message it attaches to is also role="user" — by the time a
    conversation has overflowed once, a pinned goal is almost always already
    set (``_ensure_pinned_goal`` runs on every turn), so this is the common
    case, not an edge case.
    """
    callback_context = SimpleNamespace(
        state={_PINNED_GOAL_KEY: "Fix the login bug in auth.py"}
    )
    summary = types.Content(
        role="user",
        parts=[
            types.Part(text="[CONTEXT SUMMARY — completed history only.]\n\nDid stuff.")
        ],
    )
    contents = [summary, types.Content(role="model", parts=[types.Part(text="ok")])]

    result = _prepend_pinned_goal(callback_context, contents)

    assert len(result) == 2, "goal must be merged in place, not inserted as a message"
    assert result[0] is summary
    assert "Fix the login bug in auth.py" in result[0].parts[0].text
    assert "[CONTEXT SUMMARY" in result[0].parts[0].text
    assert (result[0].role or "user").lower() != (result[1].role or "user").lower()


def test_prepend_pinned_goal_is_idempotent() -> None:
    """Calling it twice on the same summary must not double up the goal text."""
    callback_context = SimpleNamespace(state={_PINNED_GOAL_KEY: "Original goal"})
    summary = types.Content(
        role="user",
        parts=[types.Part(text="[CONTEXT SUMMARY — completed history only.]\n\nok")],
    )

    once = _prepend_pinned_goal(callback_context, [summary])
    twice = _prepend_pinned_goal(callback_context, once)

    assert twice[0].parts[0].text.count("Original goal") == 1


# ---------------------------------------------------------------------------
# Post-summarization budget enforcement
#
# handle_context_length only compresses OLDER messages away; the last
# CONTEXT_SUMMARY_PRESERVE_RECENT_MESSAGES are kept verbatim via a fixed-count
# slice with no size check. If one of those "recent" messages is itself
# oversized, summarizing older history can never bring the total under
# budget — this is the exact production incident this section regression
# tests.
# ---------------------------------------------------------------------------


def _contents_with_oversized_recent_function_response() -> list[types.Content]:
    """7 messages; the default 4-message tail holds an oversized tool result.

    to_summarize (indices 0-2) is summarized away; the preserved tail
    (indices 3-6) contains a function_call/function_response pair that is
    NOT split across the summarization boundary (both land in the tail), so
    the oversized response survives the repair pipeline intact for the new
    shrink logic to handle — isolating this test from the orphan-repair path
    already covered above.
    """
    large_payload = "token " * 4000
    return [
        types.Content(role="user", parts=[types.Part(text="start the task")]),
        types.Content(role="model", parts=[types.Part(text="sure")]),
        types.Content(role="user", parts=[types.Part(text="go ahead")]),
        types.Content(
            role="model",
            parts=[
                types.Part(
                    function_call=types.FunctionCall(
                        id="call_1", name="big_tool", args={}
                    )
                )
            ],
        ),
        types.Content(
            role="user",
            parts=[
                types.Part(
                    function_response=types.FunctionResponse(
                        id="call_1", name="big_tool", response={"result": large_payload}
                    )
                )
            ],
        ),
        types.Content(role="model", parts=[types.Part(text="next step")]),
        types.Content(role="user", parts=[types.Part(text="continue")]),
    ]


def _contents_with_oversized_recent_text_message() -> list[types.Content]:
    """6 messages; the default 4-message tail's first entry is an oversized text message.

    The oversized message is role="model" so it never lands adjacent to the
    role="user" summary message — isolating this test from the same-role
    merge repair path.
    """
    large_text = "word " * 4000
    return [
        types.Content(role="user", parts=[types.Part(text="start the task")]),
        types.Content(role="model", parts=[types.Part(text="sure")]),
        types.Content(role="model", parts=[types.Part(text=large_text)]),
        types.Content(role="user", parts=[types.Part(text="ok")]),
        types.Content(role="model", parts=[types.Part(text="continue")]),
        types.Content(role="user", parts=[types.Part(text="done")]),
    ]


@patch("src.callbacks.context_manager._litellm_completion_content")
def test_handle_context_length_shrinks_oversized_recent_tail_message(
    mock_completion,
) -> None:
    mock_completion.return_value = "Called big_tool, got a result."

    max_context_tokens = 2000
    handle_context_length = make_handle_context_length(
        domain_hints="", max_context_tokens=max_context_tokens
    )
    callback_context = _make_callback_context()
    llm_request = LlmRequest(
        contents=_contents_with_oversized_recent_function_response()
    )
    # function_call/response land at indices 3-4; both must be in the "recent
    # tail" (not summarized away). Pin n_recent=4 so the test is independent
    # of whatever CONTEXT_SUMMARY_PRESERVE_RECENT_MESSAGES the env sets.
    import src.callbacks.context_manager as _cm_mod

    with patch.object(_cm_mod.settings, "CONTEXT_SUMMARY_PRESERVE_RECENT_MESSAGES", 4):
        handle_context_length(callback_context, llm_request)

    contents = list(llm_request.contents)
    total_tokens = sum(count_tokens(c) for c in contents)
    assert total_tokens <= max_context_tokens, (
        "the old bug: summarizing older messages left the oversized recent "
        "tool result untouched, so the request was still shipped over budget"
    )

    responses = [
        part.function_response
        for content in contents
        for part in (content.parts or [])
        if part.function_response is not None
    ]
    assert len(responses) == 1, (
        "the shrunk tool result must not be dropped or duplicated"
    )
    assert responses[0].id == "call_1"
    assert responses[0].name == "big_tool"
    assert "<truncated tokens=" in responses[0].response["result"]


@patch("src.callbacks.context_manager._litellm_completion_content")
def test_handle_context_length_shrinks_oversized_plain_text_recent_message(
    mock_completion,
) -> None:
    mock_completion.return_value = "Started the task."

    max_context_tokens = 2000
    handle_context_length = make_handle_context_length(
        domain_hints="", max_context_tokens=max_context_tokens
    )
    callback_context = _make_callback_context()
    llm_request = LlmRequest(contents=_contents_with_oversized_recent_text_message())
    # oversized message at index 2; needs n_recent>=4 so it lands in the tail.
    import src.callbacks.context_manager as _cm_mod

    with patch.object(_cm_mod.settings, "CONTEXT_SUMMARY_PRESERVE_RECENT_MESSAGES", 4):
        handle_context_length(callback_context, llm_request)

    contents = list(llm_request.contents)
    total_tokens = sum(count_tokens(c) for c in contents)
    assert total_tokens <= max_context_tokens

    shrunk = [
        c
        for c in contents
        if c.parts and c.parts[0].text and "<truncated tokens=" in c.parts[0].text
    ]
    assert len(shrunk) == 1, (
        "exactly the oversized text message should have been shrunk"
    )
    assert shrunk[0].role == "model", "role must survive the shrink"


@patch("src.callbacks.context_manager._litellm_completion_content")
def test_handle_context_length_preserves_small_recent_messages_untouched(
    mock_completion,
) -> None:
    mock_completion.return_value = "Called big_tool, got a result."

    handle_context_length = make_handle_context_length(
        domain_hints="", max_context_tokens=2000
    )
    callback_context = _make_callback_context()
    original = _contents_with_oversized_recent_function_response()
    llm_request = LlmRequest(contents=list(original))
    import src.callbacks.context_manager as _cm_mod

    with patch.object(_cm_mod.settings, "CONTEXT_SUMMARY_PRESERVE_RECENT_MESSAGES", 4):
        handle_context_length(callback_context, llm_request)

    contents = list(llm_request.contents)
    calls = [
        part.function_call
        for content in contents
        for part in (content.parts or [])
        if part.function_call is not None
    ]
    assert len(calls) == 1
    assert calls[0].id == "call_1"
    assert calls[0].name == "big_tool"

    texts = [c.parts[0].text for c in contents if c.parts and c.parts[0].text]
    assert "next step" in texts, "small recent text message must survive unshrunk"
    assert "continue" in texts, "small recent text message must survive unshrunk"


@pytest.mark.asyncio
@patch(
    "src.callbacks.context_manager._litellm_acompletion_content", new_callable=AsyncMock
)
async def test_handle_context_length_async_preserves_small_recent_messages_untouched(
    mock_acompletion,
) -> None:
    mock_acompletion.return_value = "Called big_tool, got a result."

    handle_context_length_async = make_handle_context_length_async(
        domain_hints="", max_context_tokens=2000
    )
    callback_context = _make_callback_context()
    original = _contents_with_oversized_recent_function_response()
    llm_request = LlmRequest(contents=list(original))
    import src.callbacks.context_manager as _cm_mod

    with patch.object(_cm_mod.settings, "CONTEXT_SUMMARY_PRESERVE_RECENT_MESSAGES", 4):
        await handle_context_length_async(callback_context, llm_request)

    contents = list(llm_request.contents)
    calls = [
        part.function_call
        for content in contents
        for part in (content.parts or [])
        if part.function_call is not None
    ]
    assert len(calls) == 1
    assert calls[0].id == "call_1"
    assert calls[0].name == "big_tool"

    texts = [c.parts[0].text for c in contents if c.parts and c.parts[0].text]
    assert "next step" in texts, "small recent text message must survive unshrunk"
    assert "continue" in texts, "small recent text message must survive unshrunk"


@patch("src.callbacks.context_manager._litellm_completion_content")
def test_handle_context_length_shrinks_realistic_scale_incident_without_hard_stop(
    mock_completion,
) -> None:
    """The actual production incident, reproduced at real scale.

    The affected agent config was max_context_tokens=1_000_000 with a
    per-tool-result cap of 800_000 tokens -- so a single, legal tool result
    can alone consume most of the effective_limit (900_000). This verifies
    the fix's primary path (shrink succeeds, no hard-stop needed) actually
    holds at that real scale, not just in the tiny/contrived budgets used by
    the other tests above for speed and precision.
    """
    mock_completion.return_value = "Called big_tool, got a large result."

    large_payload = "token " * 700_000  # legal under an 800_000-token per-tool cap
    contents = [
        types.Content(role="user", parts=[types.Part(text="start the task")]),
        types.Content(role="model", parts=[types.Part(text="sure")]),
        types.Content(role="user", parts=[types.Part(text="go ahead")]),
        types.Content(
            role="model",
            parts=[
                types.Part(
                    function_call=types.FunctionCall(
                        id="call_1", name="big_tool", args={}
                    )
                )
            ],
        ),
        types.Content(
            role="user",
            parts=[
                types.Part(
                    function_response=types.FunctionResponse(
                        id="call_1", name="big_tool", response={"result": large_payload}
                    )
                )
            ],
        ),
        types.Content(role="model", parts=[types.Part(text="next step")]),
        types.Content(role="user", parts=[types.Part(text="continue")]),
    ]

    handle_context_length = make_handle_context_length(
        domain_hints="", max_context_tokens=1_000_000
    )
    callback_context = _make_callback_context(agent_name="spec_coder_agent")
    llm_request = LlmRequest(contents=contents)

    result = handle_context_length(callback_context, llm_request)

    assert result is None, (
        "at real incident scale the shrink pass alone must be enough -- "
        "hitting the hard-stop here would mean the fix only works for "
        "toy-sized budgets, not the actual production configuration"
    )
    total_tokens = sum(count_tokens(c) for c in llm_request.contents)
    assert total_tokens <= 1_000_000


@patch("src.callbacks.context_manager._litellm_completion_content")
def test_handle_context_length_hard_stops_when_shrink_cannot_reach_hard_ceiling(
    mock_completion,
) -> None:
    mock_completion.return_value = "Called big_tool, got a result."

    # A ceiling this tiny cannot be reached even after summarizing and
    # shrinking every message to its floor — every real message (plus the
    # truncation marker itself) still adds up to more than 1 token.
    handle_context_length = make_handle_context_length(
        domain_hints="", max_context_tokens=1
    )
    callback_context = _make_callback_context()
    llm_request = LlmRequest(
        contents=_contents_with_oversized_recent_function_response()
    )

    result = handle_context_length(callback_context, llm_request)

    assert result is not None, (
        "an unreachable hard ceiling must short-circuit, not ship an oversized request"
    )
    assert result.content is not None
    response_text = result.content.parts[0].text
    assert "too large" in response_text
    assert callback_context.state.get(_SUMMARY_STATE_KEY), (
        "the shrunk history must still be persisted so the next turn doesn't "
        "re-derive the same oversized context from scratch"
    )


@pytest.mark.asyncio
@patch(
    "src.callbacks.context_manager._litellm_acompletion_content", new_callable=AsyncMock
)
async def test_handle_context_length_async_shrinks_oversized_recent_tail_message(
    mock_acompletion,
) -> None:
    mock_acompletion.return_value = "Called big_tool, got a result."

    max_context_tokens = 2000
    handle_context_length_async = make_handle_context_length_async(
        domain_hints="", max_context_tokens=max_context_tokens
    )
    callback_context = _make_callback_context()
    llm_request = LlmRequest(
        contents=_contents_with_oversized_recent_function_response()
    )
    import src.callbacks.context_manager as _cm_mod

    with patch.object(_cm_mod.settings, "CONTEXT_SUMMARY_PRESERVE_RECENT_MESSAGES", 4):
        await handle_context_length_async(callback_context, llm_request)

    contents = list(llm_request.contents)
    total_tokens = sum(count_tokens(c) for c in contents)
    assert total_tokens <= max_context_tokens

    responses = [
        part.function_response
        for content in contents
        for part in (content.parts or [])
        if part.function_response is not None
    ]
    assert len(responses) == 1
    assert responses[0].id == "call_1"
    assert "<truncated tokens=" in responses[0].response["result"]


@pytest.mark.asyncio
@patch(
    "src.callbacks.context_manager._litellm_acompletion_content", new_callable=AsyncMock
)
async def test_handle_context_length_async_hard_stops_when_shrink_cannot_reach_hard_ceiling(
    mock_acompletion,
) -> None:
    mock_acompletion.return_value = "Called big_tool, got a result."

    handle_context_length_async = make_handle_context_length_async(
        domain_hints="", max_context_tokens=1
    )
    callback_context = _make_callback_context()
    llm_request = LlmRequest(
        contents=_contents_with_oversized_recent_function_response()
    )

    result = await handle_context_length_async(callback_context, llm_request)

    assert result is not None
    assert "too large" in result.content.parts[0].text
    assert callback_context.state.get(_SUMMARY_STATE_KEY)


def test_shrink_messages_to_budget_favors_older_oversized_message_with_leftover_budget() -> (
    None
):
    """Backward fair-share: unused budget from small recent messages flows to older ones.

    The two most-recent messages are small and must survive untouched; the
    oversized OLDEST message then gets whatever budget they didn't use,
    which is strictly more than a naive flat 1/3 split would have given it.

    Budget/message sizes are chosen at a realistic scale (thousands, not
    tens) rather than a razor-thin one: count_tokens() measures a
    types.Content/Part via a full model_dump() JSON serialization (isinstance
    BaseModel is checked before the Part/Content-specific branches), which
    adds a largely-fixed few-hundred-token JSON-schema overhead per message
    regardless of its actual text. At production scale (max_context_tokens in
    the hundreds of thousands) that overhead is negligible; at a tiny scale
    it would dominate and swamp the property this test is checking.
    """
    oldest_oversized = types.Content(
        role="user", parts=[types.Part(text="context " * 4000)]
    )
    middle_small = types.Content(role="model", parts=[types.Part(text="ok")])
    newest_small = types.Content(role="user", parts=[types.Part(text="continue")])
    messages = [oldest_oversized, middle_small, newest_small]
    budget_tokens = 3000

    result, changed_any = _shrink_messages_to_budget(messages, budget_tokens)

    assert changed_any is True
    assert result[1].parts[0].text == "ok", (
        "small newest-but-one message must be untouched"
    )
    assert result[2].parts[0].text == "continue", (
        "smallest/newest message must be untouched"
    )
    assert "<truncated tokens=" in result[0].parts[0].text
    assert count_tokens(result[0]) < count_tokens(oldest_oversized), (
        "the oversized oldest message must actually shrink"
    )
    naive_flat_share = budget_tokens // len(messages)
    assert count_tokens(result[0]) > naive_flat_share, (
        "the oldest oversized message should benefit from budget the newer, "
        "small messages left unused, not just get an even 1/N slice"
    )
    # The internal shrink target is a soft aim, not the hard ceiling itself —
    # handle_context_length's caller-side check against max_context_tokens
    # (with its built-in 10% effective_limit margin) is what actually
    # guarantees the request never ships oversized; a small overshoot here is
    # expected and absorbed by that margin, not a correctness bug.
    assert sum(count_tokens(c) for c in result) <= budget_tokens * 1.1


def test_shrink_content_to_token_budget_never_orphans_function_response() -> None:
    call_message = types.Content(
        role="model",
        parts=[
            types.Part(
                function_call=types.FunctionCall(id="call_1", name="big_tool", args={})
            )
        ],
    )
    oversized_response = types.Content(
        role="user",
        parts=[
            types.Part(
                function_response=types.FunctionResponse(
                    id="call_1", name="big_tool", response={"result": "x " * 4000}
                )
            )
        ],
    )

    shrunk, did_shrink = _shrink_content_to_token_budget(oversized_response, 50)

    assert did_shrink is True
    assert len(shrunk.parts) == 1
    fr = shrunk.parts[0].function_response
    assert fr is not None
    assert fr.id == "call_1"
    assert fr.name == "big_tool"

    repaired = _strip_orphaned_tool_results([call_message, shrunk])
    assert len(repaired) == 2, (
        "the shrunk-but-still-paired response must not be stripped"
    )
    assert repaired[1].parts[0].function_response.id == "call_1"


def test_shrink_content_to_token_budget_flattens_unrecognized_response_schema() -> None:
    """No top-level string key in _SHRINK_RESPONSE_TEXT_KEYS -> flattened fallback.

    When a tool result's payload is structured with none of the recognized
    text keys (result/content/text/message) at the top level, the whole
    response dict is JSON-serialized and shrunk into a synthetic
    {"result": ...} shape rather than left oversized or crashing on a
    missing key.
    """
    oversized_response = types.Content(
        role="user",
        parts=[
            types.Part(
                function_response=types.FunctionResponse(
                    id="call_1",
                    name="big_tool",
                    response={
                        "rows": [{"id": i, "value": "x" * 50} for i in range(500)],
                        "count": 500,
                    },
                )
            )
        ],
    )

    shrunk, did_shrink = _shrink_content_to_token_budget(oversized_response, 50)

    assert did_shrink is True
    fr = shrunk.parts[0].function_response
    assert fr is not None
    assert fr.id == "call_1", "pairing key must survive the fallback flattening"
    assert fr.name == "big_tool"
    assert list(fr.response.keys()) == ["result"], (
        "unrecognized structured schema must be flattened into the synthetic "
        "fallback shape, not left as-is or partially shrunk"
    )
    assert "<truncated tokens=" in fr.response["result"]


def test_shrink_content_to_token_budget_flattens_response_with_bulk_in_sibling_key() -> (
    None
):
    """A tool result whose bulk lives beside a small recognized text key.

    The in-place path only rewrites the first key found in
    _SHRINK_RESPONSE_TEXT_KEYS. When that key holds a short summary and the
    real payload sits in a sibling (e.g. {"result": "ok", "diff": <100k>}),
    shrinking it achieved nothing AND reported did_shrink=False -- so
    _shrink_content_to_token_budget returned the original oversized content,
    _enforce_post_summarization_budget saw the hard ceiling still exceeded,
    and the turn short-circuited with an apology instead of a review. The
    whole payload must be flattened, exactly as for a function_call whose
    bulk lives in a nested arg.
    """
    oversized_response = types.Content(
        role="user",
        parts=[
            types.Part(
                function_response=types.FunctionResponse(
                    id="call_1",
                    name="get_pr_diff",
                    response={"result": "ok", "diff": "x " * 20000},
                )
            )
        ],
    )
    budget = 500

    shrunk, did_shrink = _shrink_content_to_token_budget(oversized_response, budget)

    assert did_shrink is True, (
        "the huge sibling key must not be left unshrunk just because the "
        "recognized text key was already small"
    )
    fr = shrunk.parts[0].function_response
    assert fr is not None
    assert fr.id == "call_1", "pairing key must survive the fallback flattening"
    assert fr.name == "get_pr_diff"
    assert count_tokens(shrunk) <= budget * 1.1, (
        "the shrunk part must actually land within its budget (small "
        "overshoot from JSON re-escaping is absorbed by the caller's margin)"
    )


def test_shrink_content_to_token_budget_favors_oversized_part_over_tiny_one() -> None:
    """Fair-share across parts: a tiny part must not eat half the budget.

    A flat equal split across two parts would give the 1-token text part
    the same share as the huge function_response, wasting half the budget
    and over-shrinking the huge one. The backward fair-share pass must
    instead leave the tiny part's unused share to the oversized one.
    """
    content = types.Content(
        role="model",
        parts=[
            types.Part(
                function_response=types.FunctionResponse(
                    id="call_1", name="big_tool", response={"result": "x " * 4000}
                )
            ),
            types.Part(text="ok"),
        ],
    )
    budget = 300

    shrunk, did_shrink = _shrink_content_to_token_budget(content, budget)

    assert did_shrink is True
    assert shrunk.parts[1].text == "ok", "the tiny text part must be untouched"
    fr = shrunk.parts[0].function_response
    assert fr is not None and fr.id == "call_1"
    naive_flat_share = budget // 2
    assert count_tokens(shrunk.parts[0]) > naive_flat_share, (
        "the oversized function_response should benefit from the budget the "
        "tiny text part left unused, not just get an even 1/2 slice"
    )


def test_shrink_part_to_budget_flattens_function_call_with_non_string_args() -> None:
    """A function_call with only dict/list args must still get shrunk, not skipped.

    If none of the args are string-valued, there is nothing to shrink
    key-by-key -- the whole args payload must be flattened the same way an
    unrecognized function_response schema is, rather than silently emitting
    the oversized part unchanged.
    """
    oversized_call = types.Part(
        function_call=types.FunctionCall(
            id="call_1",
            name="big_tool",
            args={"rows": [{"id": i, "value": "x" * 50} for i in range(500)]},
        )
    )

    shrunk, did_shrink = _shrink_part_to_budget(oversized_call, 50)

    assert did_shrink is True, (
        "a function_call with only non-string args must not be silently "
        "skipped just because there was no string arg to shrink in place"
    )
    fc = shrunk.function_call
    assert fc is not None
    assert fc.id == "call_1", "pairing key must survive the fallback flattening"
    assert fc.name == "big_tool"
    assert count_tokens(shrunk) < count_tokens(oversized_call)


def test_shrink_part_to_budget_flattens_function_call_with_mixed_string_and_nested_args() -> (
    None
):
    """A function_call whose bulk lives in a nested arg alongside a small string arg.

    Per-key string shrinking only touches string-valued args -- if a small
    string arg exists alongside a huge nested dict/list arg, shrinking just
    the string leaves the real bulk completely untouched and unaccounted
    for. The whole payload must be flattened instead, exactly as when there
    are no string args at all.
    """
    oversized_call = types.Part(
        function_call=types.FunctionCall(
            id="call_1",
            name="big_tool",
            args={
                "small_key": "short string",
                "rows": [{"id": i, "value": "x" * 50} for i in range(500)],
            },
        )
    )

    shrunk, did_shrink = _shrink_part_to_budget(oversized_call, 50)

    assert did_shrink is True, (
        "the huge nested arg must not be silently left unshrunk just "
        "because a small unrelated string arg also exists"
    )
    fc = shrunk.function_call
    assert fc is not None
    assert fc.id == "call_1", "pairing key must survive the fallback flattening"
    assert fc.name == "big_tool"
    assert count_tokens(shrunk) < count_tokens(oversized_call)


def test_enforce_post_summarization_budget_logs_error_when_shrink_has_no_effect() -> (
    None
):
    """A recent tail made entirely of unshrinkable content (inline_data blobs).

    ``count_tokens`` now measures ``inline_data``/``file_data`` at a flat
    per-image cost, but ``_shrink_part_to_budget`` still has nothing it can
    safely reduce for them (see its documented limitation), so a tail of
    media-only messages legitimately shrinks to nothing. That must be logged
    loudly, not swallowed silently.

    Asserted directly against ``_enforce_post_summarization_budget`` rather than
    through ``handle_context_length``: once media is measured, any text message
    in the list (the summary, the pinned goal) absorbs the fair-share shrink and
    reports ``changed_any=True``, so the no-effect branch is no longer reachable
    from that entry point — but it is still reachable for a media-only tail, and
    it is a safety net worth keeping covered.
    """
    blob_part = types.Part(
        inline_data=types.Blob(data=b"x" * 10, mime_type="application/octet-stream")
    )
    contents = [
        types.Content(role="user" if i % 2 == 0 else "model", parts=[blob_part])
        for i in range(4)
    ]
    new_total = sum(count_tokens(c) for c in contents)
    assert new_total > 0, "media must be measured, or this test proves nothing"  # nosec

    with patch("src.callbacks.context_manager.logger") as mock_logger:
        _, hard_stop = _enforce_post_summarization_budget(
            contents,
            new_total,
            fixed_tokens=0,
            effective_limit=new_total // 4,
            hard_ceiling=new_total // 2,
            target_conversation_tokens=new_total // 4,
            agent_name="test_agent",
        )
        error_events = [c.args[0] for c in mock_logger.error.call_args_list]

    assert "contextmanager_shrink_had_no_effect_despite_overflow" in error_events  # nosec
    # Nothing could be reclaimed, so the wall still stands and the caller must
    # short-circuit rather than ship a request the provider will reject.
    assert hard_stop is True  # nosec
