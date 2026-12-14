"""Plugin that converts transient LLM API errors into a user-facing fallback."""

from __future__ import annotations

import json
from typing import Any

from google.adk.agents.callback_context import CallbackContext
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.plugins.base_plugin import BasePlugin
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.tool_context import ToolContext
from google.genai import types

from src.browser.context_overflow import is_context_overflow_error
from src.callbacks.context_manager import clear_stored_summary, count_tokens
from src.config.context_budget import resolve_model_context_window
from src.logging import get_logger

logger = get_logger(__name__)

# Fraction of the model window at which a bare 400 is attributed to context
# overflow.  The LiteLLM gateway rewrites Anthropic's specific
# "input length and `max_tokens` exceed context limit" into a generic
# "The request was invalid. Please check your input and try again.", which
# matches no error-string heuristic — so attribution has to come from measuring
# the prompt we actually sent rather than from parsing the message.
_OVERFLOW_ATTRIBUTION_RATIO = 0.85

# Sentinel tool name: invalid tool-arg JSON dies in LiteLLM before any real
# tool runs. Returning plain model text makes ADK treat the turn as final
# (is_final_response). Emitting this function_call keeps the agent loop alive;
# on_tool_error then returns a soft error the model can retry from.
_INVALID_TOOL_JSON_SENTINEL = "__invalid_tool_call_json__"

_INVALID_TOOL_JSON_MESSAGE = (
    "The last tool call was dropped because its arguments were not valid JSON "
    '(often an unescaped " inside value). Retry with a flat object, e.g. '
    '{"action": "tap", "value": "Log in"} (accessibility id is the default). '
    "For xpath use single quotes only: "
    '{"action": "tap", "using": "xpath", "value": "//*[@content-desc=\'Log in\']"}. '
    'For uiautomator keep Java " and escape them in JSON (\\").'
)

_OVERFLOW_USER_MESSAGE = (
    "No response from the agent — this conversation's context grew past what "
    "the model accepts, so the request was rejected before it ran. The history "
    "has been compressed for the next turn; please re-send your request. If it "
    "keeps happening, start a new thread."
)

# Per-code user-facing messages for transient LLM API failures.
_ANTHROPIC_ERROR_MESSAGES: dict[int, str] = {
    500: (
        "No response from the agent — the LLM API encountered an unexpected "
        "internal error (500: api_error). Please try again."
    ),
    504: (
        "No response from the agent — the LLM API request timed out "
        "(504: timeout_error). Please try again."
    ),
    529: (
        "No response from the agent — the LLM API is temporarily overloaded "
        "(529: overloaded_error). Please try again in a few moments."
    ),
}

_HANDLED_STATUS_CODES: frozenset[int] = frozenset(_ANTHROPIC_ERROR_MESSAGES)


def _get_status_code(error: Exception) -> int | None:
    """Return the HTTP status code from an Anthropic or httpx error, or None."""
    code = getattr(error, "status_code", None)
    if isinstance(code, int):
        return code
    response = getattr(error, "response", None)
    if response is not None:
        code = getattr(response, "status_code", None)
        if isinstance(code, int):
            return code
    return None


def _measure_prompt_tokens(llm_request: LlmRequest) -> int:
    """Return our best estimate of the prompt tokens in *llm_request*.

    Counts everything the provider bills: system instruction, conversation, and
    the tool-declaration block.
    """
    config = getattr(llm_request, "config", None)
    return (
        count_tokens(getattr(config, "system_instruction", None))
        + count_tokens(getattr(llm_request, "contents", None) or [])
        + count_tokens(getattr(config, "tools", None))
    )


class AnthropicErrorHandlerPlugin(BasePlugin):
    """Intercept transient LLM API errors and return a safe fallback response.

    Handles HTTP 500 (api_error), 504 (timeout_error), and 529 (overloaded_error),
    plus HTTP 400s attributable to context overflow.  Invalid tool-call JSON is
    turned into a soft tool failure so the agent can retry in-loop instead of
    ending the turn.  All other errors propagate normally.
    """

    def __init__(self) -> None:
        super().__init__(name="anthropic_error_handler")

    async def on_model_error_callback(
        self,
        *,
        callback_context: CallbackContext,
        llm_request: LlmRequest,
        error: Exception,
    ) -> LlmResponse | None:
        """Return a fallback LlmResponse for handled Anthropic errors; None otherwise."""
        if isinstance(error, json.JSONDecodeError):
            logger.warning(
                "model_tool_call_invalid_json",
                error_detail=str(error)[:200],
                agent=getattr(callback_context, "agent_name", "unknown"),
            )
            # Function call (not text): ADK continues the tool loop; text would
            # be is_final_response and stop the session turn.
            return LlmResponse(
                content=types.Content(
                    role="model",
                    parts=[
                        types.Part.from_function_call(
                            name=_INVALID_TOOL_JSON_SENTINEL,
                            args={},
                        )
                    ],
                )
            )

        status_code = _get_status_code(error)

        if status_code == 400:
            return self._handle_bad_request(callback_context, llm_request, error)

        if status_code not in _HANDLED_STATUS_CODES:
            return None

        logger.warning(
            "anthropic_api_error_handled",
            status_code=status_code,
            error_type=type(error).__name__,
            agent=getattr(callback_context, "agent_name", "unknown"),
        )
        message = _ANTHROPIC_ERROR_MESSAGES[status_code]
        return LlmResponse(
            content=types.Content(
                role="model",
                parts=[types.Part(text=message)],
            )
        )

    async def on_tool_error_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],  # noqa: ARG002
        tool_context: ToolContext,  # noqa: ARG002
        error: Exception,  # noqa: ARG002
    ) -> dict[str, Any] | None:
        """Convert the invalid-JSON sentinel call into a recoverable tool result."""
        if getattr(tool, "name", None) != _INVALID_TOOL_JSON_SENTINEL:
            return None
        return {
            "error": "INVALID_TOOL_CALL_JSON",
            "error_message": _INVALID_TOOL_JSON_MESSAGE,
            "suggestion": (
                "Retry the same tool with valid JSON. Prefer accessibility id "
                "(omit using). xpath: single quotes in value. uiautomator: "
                'escape Java " as \\" in the JSON string.'
            ),
        }

    def _handle_bad_request(
        self,
        callback_context: CallbackContext,
        llm_request: LlmRequest,
        error: Exception,
    ) -> LlmResponse | None:
        """Attribute a 400 to context overflow by measurement, or let it propagate.

        A 400 is terminal — retrying sends the same bytes and fails identically.
        The two cases look the same through the gateway, so we distinguish them
        by measuring the prompt instead of parsing the message, and always log the
        measurement so an opaque 400 is diagnosable from the log line alone.
        """
        agent = getattr(callback_context, "agent_name", "unknown")
        prompt_tokens = _measure_prompt_tokens(llm_request)
        window = resolve_model_context_window(llm_request.model)
        threshold = int(window * _OVERFLOW_ATTRIBUTION_RATIO)
        message_says_overflow = is_context_overflow_error(str(error))
        near_ceiling = prompt_tokens >= threshold

        if not (message_says_overflow or near_ceiling):
            # A genuine malformed-request bug.  Log the measurement (so the next
            # 400 is cheap to triage) and propagate rather than masking it behind
            # a misleading "context too large" message.
            logger.warning(
                "model_bad_request_not_context_overflow",
                agent=agent,
                model=llm_request.model,
                estimated_prompt_tokens=prompt_tokens,
                model_context_window=window,
                message_count=len(llm_request.contents or []),
            )
            return None

        logger.error(
            "model_bad_request_context_overflow",
            agent=agent,
            model=llm_request.model,
            estimated_prompt_tokens=prompt_tokens,
            model_context_window=window,
            attribution_threshold=threshold,
            matched_error_message=message_says_overflow,
            message_count=len(llm_request.contents or []),
            hint=(
                "Prompt exceeded the model window. Check the agent's "
                "max_context_tokens / max_tokens against "
                "src.config.context_budget.resolve_effective_limit."
            ),
        )
        # Recompress from the session log next turn instead of restoring the same
        # oversized history.
        clear_stored_summary(callback_context)
        return LlmResponse(
            content=types.Content(
                role="model",
                parts=[types.Part(text=_OVERFLOW_USER_MESSAGE)],
            )
        )
