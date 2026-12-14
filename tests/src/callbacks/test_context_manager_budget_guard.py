"""End-to-end tests for the pre-flight context budget guard.

Exercises ``make_handle_context_length_async`` against a real ``LlmRequest`` to
pin the two accounting gaps that produced an unrecoverable HTTP 400 in
production:

* the tool-declaration block was never counted, and
* the reserved output tokens were never subtracted from the window,

so the guard passed a request whose true size exceeded the model's context
window and the provider rejected it.
"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

import pytest  # noqa: E402
from google.adk.agents.callback_context import CallbackContext  # noqa: E402
from google.adk.models.llm_request import LlmRequest  # noqa: E402
from google.genai import types  # noqa: E402

from src.callbacks.context_manager import (  # noqa: E402
    count_tokens,
    make_handle_context_length_async,
)
from src.config.settings import settings  # noqa: E402

MODEL = "openai/claude-sonnet-5"
SONNET_WINDOW = 1_000_000


def _ctx() -> MagicMock:
    ctx = MagicMock(spec=CallbackContext)
    ctx.agent_name = "spec_coder_agent"
    ctx.state = {}
    return ctx


def _tool_block(declaration_count: int) -> types.Tool:
    """A tool block shaped like a real agent's — spec_coder_agent ships 49."""
    return types.Tool(
        function_declarations=[
            types.FunctionDeclaration(
                name=f"tool_{i}",
                description=(
                    "Performs a well-documented operation against the session "
                    "workspace and returns a structured result. " * 4
                ),
                parameters=types.Schema(
                    type=types.Type.OBJECT,
                    properties={
                        f"param_{j}": types.Schema(
                            type=types.Type.STRING,
                            description="A described parameter value. " * 3,
                        )
                        for j in range(5)
                    },
                ),
            )
            for i in range(declaration_count)
        ]
    )


def _request(
    *, message_count: int, tokens_per_message: int, declaration_count: int = 0
) -> LlmRequest:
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
        config=types.GenerateContentConfig(
            system_instruction="You are a coding agent.",
            tools=[_tool_block(declaration_count)] if declaration_count else None,
        ),
    )


@pytest.fixture(autouse=True)
def _no_summarizer_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the summarization path offline and deterministic."""
    monkeypatch.setattr(
        "src.callbacks.context_manager._litellm_acompletion_content",
        lambda **_kwargs: (_ for _ in ()).throw(RuntimeError("offline")),
    )
    monkeypatch.setattr(settings, "CONTEXT_BUDGET_SAFETY_MARGIN_TOKENS", 32_000)


@pytest.mark.asyncio
async def test_tool_declarations_count_toward_the_budget() -> None:
    """Same conversation, differing only by toolset size: one must overflow.

    Before the fix both were measured identically, because config.tools was
    excluded from the total.
    """
    handler = make_handle_context_length_async(
        domain_hints="file paths",
        max_context_tokens=60_000,
        max_output_tokens=0,
    )

    without_tools = _request(message_count=20, tokens_per_message=1_100)
    with_tools = _request(
        message_count=20, tokens_per_message=1_100, declaration_count=400
    )
    tool_tokens = count_tokens(with_tools.config.tools)
    assert tool_tokens > 10_000  # nosec — the omission was material

    before_without = len(without_tools.contents)
    before_with = len(with_tools.contents)

    await handler(_ctx(), without_tools)
    await handler(_ctx(), with_tools)

    assert len(without_tools.contents) == before_without  # nosec — stayed under
    assert len(with_tools.contents) < before_with  # nosec — tools tipped it over


@pytest.mark.asyncio
async def test_output_reservation_shrinks_the_input_budget() -> None:
    """A large reserved response must reduce how much prompt is allowed.

    The production config reserved 128,000 output tokens and none of it was
    subtracted, which is what let a 1M-window model be handed ~998k of prompt.
    """
    conversation = {"message_count": 24, "tokens_per_message": 1_500}

    no_reservation = _request(**conversation)
    big_reservation = _request(**conversation)

    lenient = make_handle_context_length_async(
        domain_hints="file paths",
        max_context_tokens=SONNET_WINDOW,
        max_output_tokens=0,
    )
    strict = make_handle_context_length_async(
        domain_hints="file paths",
        max_context_tokens=SONNET_WINDOW,
        max_output_tokens=SONNET_WINDOW - 40_000,  # leaves ~8k of input room
    )

    before = len(no_reservation.contents)
    await lenient(_ctx(), no_reservation)
    assert len(no_reservation.contents) == before  # nosec — plenty of room

    before = len(big_reservation.contents)
    await strict(_ctx(), big_reservation)
    assert len(big_reservation.contents) < before  # nosec — reservation bit


@pytest.mark.asyncio
async def test_request_left_within_the_provider_window() -> None:
    """The invariant the incident violated: what we send must fit the window.

    Reproduces the production configuration (trigger == window, 128k reserved)
    against an oversized session and asserts the outgoing request would be
    accepted.
    """
    max_output = 128_000
    handler = make_handle_context_length_async(
        domain_hints="file paths",
        max_context_tokens=SONNET_WINDOW,
        max_output_tokens=max_output,
    )
    request = _request(
        message_count=200, tokens_per_message=5_000, declaration_count=50
    )
    assert count_tokens(request.contents) > SONNET_WINDOW  # nosec — starts too big

    await handler(_ctx(), request)

    final_prompt = (
        count_tokens(request.config.system_instruction)
        + count_tokens(request.contents)
        + count_tokens(request.config.tools)
    )
    assert final_prompt + max_output <= SONNET_WINDOW  # nosec


@pytest.mark.asyncio
async def test_summary_failure_still_yields_a_bounded_request() -> None:
    """Even with the summarizer LLM unavailable, the result must be bounded.

    The autouse fixture makes every summarization call raise, so this exercises
    the fallback path — where the old code returned a full-size context.
    """
    max_output = 128_000
    handler = make_handle_context_length_async(
        domain_hints="file paths",
        max_context_tokens=SONNET_WINDOW,
        max_output_tokens=max_output,
    )
    request = _request(message_count=300, tokens_per_message=4_000)

    await handler(_ctx(), request)

    total = count_tokens(request.config.system_instruction) + count_tokens(
        request.contents
    )
    assert total + max_output <= SONNET_WINDOW  # nosec


@pytest.mark.asyncio
async def test_within_budget_request_is_left_alone() -> None:
    """The guard must not disturb ordinary conversations."""
    handler = make_handle_context_length_async(
        domain_hints="file paths",
        max_context_tokens=SONNET_WINDOW,
        max_output_tokens=32_678,
    )
    request = _request(message_count=6, tokens_per_message=50)
    snapshot = [c.model_copy(deep=True) for c in request.contents]

    result = await handler(_ctx(), request)

    assert result is None  # nosec — no short-circuit response
    assert len(request.contents) == len(snapshot)  # nosec
    assert request.contents[-1].parts[0].text == snapshot[-1].parts[0].text  # nosec


@pytest.mark.asyncio
async def test_within_budget_request_repairs_same_role_adjacency() -> None:
    """Every outbound request must satisfy strict alternating-role providers."""
    handler = make_handle_context_length_async(
        domain_hints="file paths",
        max_context_tokens=SONNET_WINDOW,
        max_output_tokens=32_678,
    )
    request = _request(message_count=1, tokens_per_message=1)
    request.contents = [
        types.Content(role="user", parts=[types.Part(text="first request")]),
        types.Content(role="user", parts=[types.Part(text="second request")]),
        types.Content(role="model", parts=[types.Part(text="acknowledged")]),
    ]

    result = await handler(_ctx(), request)

    assert result is None  # nosec — no short-circuit response
    assert [content.role for content in request.contents] == [
        "user",
        "model",
        "user",
        "model",
    ]
    assert request.contents[1].parts[0].text == "[Context preserved.]"
    assert request.contents[2].parts[0].text == "second request"
