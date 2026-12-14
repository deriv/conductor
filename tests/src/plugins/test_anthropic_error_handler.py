"""Unit tests for the Anthropic API error handler plugin."""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest
from google.adk.agents.callback_context import CallbackContext
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.genai import types

from src.plugins.anthropic_error_handler import (
    _ANTHROPIC_ERROR_MESSAGES,
    _HANDLED_STATUS_CODES,
    _INVALID_TOOL_JSON_MESSAGE,
    _INVALID_TOOL_JSON_SENTINEL,
    AnthropicErrorHandlerPlugin,
    _get_status_code,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _error_with_status_code(code: int) -> Exception:
    """Build a minimal exception that carries a status_code attribute."""
    err = Exception(f"api error {code}")
    err.status_code = code  # type: ignore[attr-defined]
    return err


def _error_with_response_status_code(code: int) -> Exception:
    """Build an exception whose status code is nested on a .response attribute."""
    response = MagicMock()
    response.status_code = code
    err = Exception(f"httpx error {code}")
    err.response = response  # type: ignore[attr-defined]
    return err


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def plugin() -> AnthropicErrorHandlerPlugin:
    return AnthropicErrorHandlerPlugin()


@pytest.fixture
def ctx() -> MagicMock:
    mock = MagicMock(spec=CallbackContext)
    mock.agent_name = "test-agent"
    return mock


@pytest.fixture
def req() -> MagicMock:
    return MagicMock(spec=LlmRequest)


# ---------------------------------------------------------------------------
# _get_status_code helper
# ---------------------------------------------------------------------------


class TestGetStatusCode:
    def test_returns_status_code_attribute(self) -> None:
        assert _get_status_code(_error_with_status_code(529)) == 529  # nosec

    def test_returns_response_status_code(self) -> None:
        assert _get_status_code(_error_with_response_status_code(504)) == 504  # nosec

    def test_prefers_direct_status_code_over_response(self) -> None:
        err = _error_with_status_code(500)
        err.response = MagicMock(status_code=999)  # type: ignore[attr-defined]
        assert _get_status_code(err) == 500  # nosec

    def test_returns_none_when_no_code(self) -> None:
        assert _get_status_code(ValueError("network blip")) is None  # nosec

    def test_ignores_non_int_status_code(self) -> None:
        err = Exception("bad")
        err.status_code = "529"  # type: ignore[attr-defined]  # string, not int
        assert _get_status_code(err) is None  # nosec


# ---------------------------------------------------------------------------
# on_model_error_callback — handled codes
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("code", sorted(_HANDLED_STATUS_CODES))
async def test_handled_codes_return_fallback_response(
    plugin: AnthropicErrorHandlerPlugin,
    ctx: MagicMock,
    req: MagicMock,
    code: int,
) -> None:
    result = await plugin.on_model_error_callback(
        callback_context=ctx, llm_request=req, error=_error_with_status_code(code)
    )

    assert result is not None  # nosec
    assert isinstance(result, LlmResponse)  # nosec
    assert result.content is not None  # nosec
    parts = result.content.parts
    assert parts is not None  # nosec
    assert parts[0].text == _ANTHROPIC_ERROR_MESSAGES[code]  # nosec


@pytest.mark.asyncio
@pytest.mark.parametrize("code", sorted(_HANDLED_STATUS_CODES))
async def test_handled_codes_via_response_attribute(
    plugin: AnthropicErrorHandlerPlugin,
    ctx: MagicMock,
    req: MagicMock,
    code: int,
) -> None:
    """Status code nested on error.response is also handled."""
    result = await plugin.on_model_error_callback(
        callback_context=ctx,
        llm_request=req,
        error=_error_with_response_status_code(code),
    )

    assert result is not None  # nosec
    assert result.content is not None  # nosec
    parts = result.content.parts
    assert parts is not None  # nosec
    assert parts[0].text == _ANTHROPIC_ERROR_MESSAGES[code]  # nosec


# ---------------------------------------------------------------------------
# on_model_error_callback — unhandled codes propagate
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("code", [401, 403, 422, 503])
async def test_unhandled_codes_return_none(
    plugin: AnthropicErrorHandlerPlugin,
    ctx: MagicMock,
    req: MagicMock,
    code: int,
) -> None:
    result = await plugin.on_model_error_callback(
        callback_context=ctx, llm_request=req, error=_error_with_status_code(code)
    )
    assert result is None  # nosec


# ---------------------------------------------------------------------------
# on_model_error_callback — HTTP 400
#
# A 400 is terminal: retrying sends identical bytes and fails identically. It
# has two causes that look the same through the LiteLLM gateway, which rewrites
# Anthropic's "input length and `max_tokens` exceed context limit" into a bare
# "The request was invalid. Please check your input and try again." They are
# separated by measuring the prompt, not by parsing the message.
# ---------------------------------------------------------------------------

_GATEWAY_GENERIC_400 = (
    "litellm.BadRequestError: OpenAIException - The request was invalid. "
    "Please check your input and try again. LiteLLM Retried: 2 times"
)


def _request(*, message_count: int, tokens_per_message: int) -> LlmRequest:
    """Build a real LlmRequest whose prompt weighs roughly as asked."""
    filler = "token " * tokens_per_message
    return LlmRequest(
        model="openai/claude-sonnet-5",
        contents=[
            types.Content(
                role="user" if i % 2 == 0 else "model",
                parts=[types.Part(text=filler)],
            )
            for i in range(message_count)
        ],
        config=types.GenerateContentConfig(system_instruction="You are helpful."),
    )


@pytest.mark.asyncio
async def test_small_prompt_400_propagates_as_a_real_bug(
    plugin: AnthropicErrorHandlerPlugin, ctx: MagicMock
) -> None:
    """A malformed request must not be masked behind a 'context too large' reply."""
    result = await plugin.on_model_error_callback(
        callback_context=ctx,
        llm_request=_request(message_count=2, tokens_per_message=10),
        error=_error_with_status_code(400),
    )
    assert result is None  # nosec


@pytest.mark.asyncio
async def test_explicit_overflow_message_is_handled_at_any_prompt_size(
    plugin: AnthropicErrorHandlerPlugin, ctx: MagicMock
) -> None:
    """Anthropic's own phrasing reaches us verbatim on the direct SDK path."""
    err = _error_with_status_code(400)
    err.args = (
        "input length and `max_tokens` exceed context limit: 990443 + 128000 > 1000000",
    )
    result = await plugin.on_model_error_callback(
        callback_context=ctx,
        llm_request=_request(message_count=2, tokens_per_message=10),
        error=err,
    )
    assert result is not None  # nosec
    assert result.content is not None  # nosec
    parts = result.content.parts
    assert parts is not None  # nosec
    assert "context" in (parts[0].text or "").lower()  # nosec


@pytest.mark.asyncio
async def test_generic_gateway_400_on_a_near_ceiling_prompt_is_attributed(
    plugin: AnthropicErrorHandlerPlugin,
) -> None:
    """The production case: opaque message, but the prompt was near the window.

    Attribution comes from the measurement, so the user gets an actionable reply
    instead of a raw stack trace, and the stored summary is cleared so the next
    turn recompresses instead of restoring the same oversized history.
    """
    state: dict[str, object] = {
        "_ctx_summary": [{"role": "user"}],
        "_ctx_original_count": 500,
    }
    ctx = MagicMock(spec=CallbackContext)
    ctx.agent_name = "spec_coder_agent"
    ctx.state = state

    err = _error_with_status_code(400)
    err.args = (_GATEWAY_GENERIC_400,)
    # ~900k tokens: above the 85% attribution threshold for a 1M window.
    result = await plugin.on_model_error_callback(
        callback_context=ctx,
        llm_request=_request(message_count=180, tokens_per_message=5_000),
        error=err,
    )

    assert result is not None  # nosec
    assert state["_ctx_summary"] is None  # nosec — summary cleared
    assert state["_ctx_original_count"] == 0  # nosec


@pytest.mark.asyncio
async def test_error_without_status_code_returns_none(
    plugin: AnthropicErrorHandlerPlugin,
    ctx: MagicMock,
    req: MagicMock,
) -> None:
    result = await plugin.on_model_error_callback(
        callback_context=ctx,
        llm_request=req,
        error=ValueError("unexpected connection error"),
    )
    assert result is None  # nosec


@pytest.mark.asyncio
async def test_invalid_tool_call_json_emits_sentinel_function_call(
    plugin: AnthropicErrorHandlerPlugin,
    ctx: MagicMock,
    req: MagicMock,
) -> None:
    """Plain text would end the turn; a function_call keeps the agent loop alive."""
    error = json.JSONDecodeError("Expecting ',' delimiter", '{"action":', 10)
    result = await plugin.on_model_error_callback(
        callback_context=ctx, llm_request=req, error=error
    )
    assert result is not None  # nosec
    calls = result.get_function_calls()
    assert len(calls) == 1  # nosec
    assert calls[0].name == _INVALID_TOOL_JSON_SENTINEL  # nosec


@pytest.mark.asyncio
async def test_invalid_tool_json_sentinel_tool_error_returns_soft_error(
    plugin: AnthropicErrorHandlerPlugin,
) -> None:
    tool = MagicMock()
    tool.name = _INVALID_TOOL_JSON_SENTINEL
    result = await plugin.on_tool_error_callback(
        tool=tool,
        tool_args={},
        tool_context=MagicMock(),
        error=ValueError("Tool not found"),
    )
    assert result is not None  # nosec
    assert result["error"] == "INVALID_TOOL_CALL_JSON"  # nosec
    assert result["error_message"] == _INVALID_TOOL_JSON_MESSAGE  # nosec


@pytest.mark.asyncio
async def test_on_tool_error_ignores_unrelated_tools(
    plugin: AnthropicErrorHandlerPlugin,
) -> None:
    tool = MagicMock()
    tool.name = "mobile_tool"
    result = await plugin.on_tool_error_callback(
        tool=tool,
        tool_args={},
        tool_context=MagicMock(),
        error=RuntimeError("boom"),
    )
    assert result is None  # nosec


# ---------------------------------------------------------------------------
# Plugin identity
# ---------------------------------------------------------------------------


def test_plugin_name() -> None:
    assert AnthropicErrorHandlerPlugin().name == "anthropic_error_handler"  # nosec
