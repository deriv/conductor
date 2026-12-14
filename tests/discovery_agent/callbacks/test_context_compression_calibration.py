"""Tests for billed-usage calibration in discovery_agent's context fork.

The self-managed agents (web_quality_automation_engineer, product_analyst)
run their own ``handle_context_length`` and are excluded from the global
context-summarization plugin's before-model check — but the plugin's
after-model hook still records the provider's billed prompt size for them,
and the fork's gate now scales its estimate by billed/estimated, same as the
shared guard.  These tests pin that behavior.
"""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

import pytest
from google.adk.agents.callback_context import CallbackContext
from google.adk.models.llm_request import LlmRequest
from google.genai import types

from discovery_agent.callbacks.context_compression import handle_context_length
from discovery_agent.callbacks.token_counter import _count_tokens
from src.callbacks.context_manager import (
    _LAST_BILLED_PROMPT_STATE_KEY,
    _LAST_ESTIMATED_PROMPT_STATE_KEY,
    count_tokens,
)
from src.config.settings import settings

MODEL = "anthropic/claude-sonnet-5"


def _ctx(state: dict | None = None) -> MagicMock:
    ctx = MagicMock(spec=CallbackContext)
    ctx.agent_name = "web_quality_automation_engineer"
    ctx.state = state if state is not None else {}
    return ctx


def _as_sent_estimate(request: LlmRequest) -> int:
    return (
        count_tokens(request.config.system_instruction)
        + count_tokens(request.config.tools if request.config else None)
        + count_tokens(request.contents)
    )


def _request(*, message_count: int, tokens_per_message: int) -> LlmRequest:
    filler = "token " * tokens_per_message
    return LlmRequest(
        model=MODEL,
        contents=[
            types.Content(
                role="user" if i % 2 == 0 else "model",
                parts=[types.Part(text=f"{i} {filler}")],
            )
            for i in range(message_count)
        ],
        config=types.GenerateContentConfig(system_instruction="You are helpful."),
    )


@pytest.fixture(autouse=True)
def _no_summarizer_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the summarization path offline and deterministic."""

    async def _offline(**_kwargs: object) -> str:
        raise RuntimeError("offline")

    async def _noop_pin(*_args: object, **_kwargs: object) -> None:
        return None

    monkeypatch.setattr(
        "discovery_agent.callbacks.context_compression._litellm_completion_content",
        _offline,
    )
    monkeypatch.setattr(
        "discovery_agent.callbacks.context_compression._ensure_pinned_goal_async",
        _noop_pin,
    )


def _run(ctx: MagicMock, request: LlmRequest):
    return asyncio.run(handle_context_length(ctx, request))


def test_guard_fires_on_calibrated_overflow_that_raw_estimate_misses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Measured under the trigger, but billed reality says ~1.8x that.

    Calibration still covers screenshots injected after this callback. Tool
    declarations are counted in the raw estimate now (same as the shared guard).
    Pin a 600k configured ceiling so the uncalibrated 480k fixture sits under
    the trigger; production Grok agents cap at 200k for the price cliff.
    """
    monkeypatch.setattr(
        settings, "WEB_QUALITY_AUTOMATION_ENGINEER_MAX_CONTEXT_TOKENS", 600_000
    )
    control = _request(message_count=80, tokens_per_message=5_000)
    measured = count_tokens(control.contents)
    assert measured < int(600_000 * 0.9)  # nosec — under the trigger uncalibrated
    _run(_ctx(), control)
    control_len = len(control.contents)

    state: dict = {
        _LAST_ESTIMATED_PROMPT_STATE_KEY: 300_000,
        _LAST_BILLED_PROMPT_STATE_KEY: 540_000,  # ratio 1.8x
    }
    request = _request(message_count=80, tokens_per_message=5_000)
    _run(_ctx(state), request)

    assert len(control.contents) == control_len  # nosec — raw estimate passed
    # Calibration tipped it over: history was compressed to the summary shape
    # ([CONTEXT SUMMARY] + preserved recent tail), shorter than the original.
    assert len(request.contents) < control_len  # nosec


def test_within_limits_call_records_the_estimate_it_acted_on() -> None:
    state: dict = {}
    request = _request(message_count=6, tokens_per_message=50)

    result = _run(_ctx(state), request)

    assert result is None  # nosec
    recorded = state.get(_LAST_ESTIMATED_PROMPT_STATE_KEY)
    assert isinstance(recorded, int)  # nosec
    assert recorded == _as_sent_estimate(request)  # nosec


def test_summarizing_call_records_the_as_sent_estimate() -> None:
    """After compression the recorded estimate must match the shrunk request,
    so next turn's ratio isn't computed against the pre-summary size."""
    state: dict = {
        _LAST_ESTIMATED_PROMPT_STATE_KEY: 300_000,
        _LAST_BILLED_PROMPT_STATE_KEY: 900_000,  # force calibration over the limit
    }
    request = _request(message_count=80, tokens_per_message=5_000)

    _run(_ctx(state), request)

    recorded = state.get(_LAST_ESTIMATED_PROMPT_STATE_KEY)
    assert isinstance(recorded, int)  # nosec
    assert recorded == _as_sent_estimate(request)  # nosec
    assert recorded < 500_000  # nosec — reflects the shrunk prompt, not the original


def test_estimate_includes_tool_declaration_tokens() -> None:
    request = _request(message_count=4, tokens_per_message=20)
    request.config.tools = [
        types.Tool(
            function_declarations=[
                types.FunctionDeclaration(
                    name="browser_tool",
                    description="x" * 8_000,
                )
            ]
        )
    ]
    without_tools = count_tokens(request.config.system_instruction) + count_tokens(
        request.contents
    )
    tool_tokens = count_tokens(request.config.tools)
    assert tool_tokens > 1_000  # nosec — the declaration is the gap this pins

    state: dict = {}
    _run(_ctx(state), request)

    recorded = state[_LAST_ESTIMATED_PROMPT_STATE_KEY]
    assert recorded == without_tools + tool_tokens  # nosec
    assert recorded == _as_sent_estimate(request)  # nosec


# ---------------------------------------------------------------------------
# token_counter image pricing
# ---------------------------------------------------------------------------


def _png_header(width: int, height: int) -> bytes:
    import struct

    return (
        b"\x89PNG\r\n\x1a\n"
        + b"\x00\x00\x00\x0dIHDR"
        + struct.pack(">II", width, height)
        + b"\x08\x02\x00\x00\x00"
        + b"\x00" * 32
    )


def test_inline_image_part_priced_by_dimensions() -> None:
    """800x600 -> ceil(480000/750) = 640 tokens, not a flat 1500."""
    part = types.Part(
        inline_data=types.Blob(mime_type="image/png", data=_png_header(800, 600))
    )
    assert _count_tokens(part) == 640  # nosec


def test_base64_image_dict_priced_by_dimensions() -> None:
    import base64

    payload = {
        "type": "image",
        "source": {
            "type": "base64",
            "media_type": "image/png",
            "data": base64.b64encode(_png_header(800, 600)).decode(),
        },
    }
    assert _count_tokens(payload) == 640  # nosec


# ---------------------------------------------------------------------------
# Hard-ceiling / output-reservation budget math (ported from the shared guard)
# ---------------------------------------------------------------------------


def test_output_reservation_shrinks_the_trigger_below_configured_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A configured limit equal to the model window must not give a 900k trigger.

    Old fork math: 90% of configured (1M) = 900k, while the provider bills the
    prompt + the fork agents' 128k output reservation against the same 1M
    window — a request measured at 800k would sail through and be rejected.
    New math: 90% of min(1M, 1M - 128k - 32k margin) = 756k, so it summarizes.
    """
    monkeypatch.setattr(
        settings, "WEB_QUALITY_AUTOMATION_ENGINEER_MAX_CONTEXT_TOKENS", 1_000_000
    )
    monkeypatch.setattr(settings, "CONTEXT_BUDGET_SAFETY_MARGIN_TOKENS", 32_000)

    # Land the measured size strictly between the two triggers: above the new
    # 756k, below the old 900k.
    request = _request(message_count=200, tokens_per_message=5_000)
    while request.contents and not (760_000 < count_tokens(request.contents) < 890_000):
        request.contents.pop()
    measured = count_tokens(request.contents)
    assert 760_000 < measured < 890_000  # nosec — the discriminating band

    before = len(request.contents)
    _run(_ctx(), request)

    assert len(request.contents) < before  # nosec — summarized under the new math


def test_unshrinkable_recent_image_tail_hard_stops_instead_of_sending(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Even after summarize + shrink the provider's wall can remain exceeded —
    then the fork must short-circuit with a bounded response, not ship a
    request the provider rejects with an unrecoverable 400.
    """
    # hard = min(2_000, window - 128k - margin) = 2_000; effective = 1_800.
    monkeypatch.setattr(
        settings, "WEB_QUALITY_AUTOMATION_ENGINEER_MAX_CONTEXT_TOKENS", 2_000
    )

    # Three unparseable-dimension images in the final (preserved) message:
    # ~4,800 unshrinkable tokens against a 2,000 hard ceiling.
    image_message = types.Content(
        role="user",
        parts=[
            types.Part(
                inline_data=types.Blob(
                    mime_type="image/png", data=b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
                )
            )
            for _ in range(3)
        ],
    )
    request = LlmRequest(
        model=MODEL,
        contents=[
            types.Content(role="user", parts=[types.Part(text="token " * 5_000)]),
            types.Content(role="model", parts=[types.Part(text="token " * 5_000)]),
            types.Content(role="user", parts=[types.Part(text="token " * 5_000)]),
            types.Content(role="model", parts=[types.Part(text="token " * 5_000)]),
            image_message,
        ],
        config=types.GenerateContentConfig(system_instruction="You are helpful."),
    )

    state: dict = {}
    result = _run(_ctx(state), request)

    assert result is not None  # nosec — hard-stopped, request not sent
    assert result.content is not None  # nosec
    parts = result.content.parts
    assert parts is not None  # nosec
    assert "too large" in (parts[0].text or "")  # nosec
    assert state["_ctx_summary"]  # nosec — shrunk history persisted for next turn
    # No estimate recorded: no model call happened, so there is no billed
    # counterpart to pair it with.
    assert _LAST_ESTIMATED_PROMPT_STATE_KEY not in state  # nosec
