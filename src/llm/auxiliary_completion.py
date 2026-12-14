"""Auxiliary LLM completions via the LiteLLM OpenAI-compatible proxy.

Used for context summarization, session naming, Slack proactive classify, and
similar non-ADK call sites. Always routes through ``settings.OPENAI_BASE_URL``.
"""

from __future__ import annotations

import asyncio
import warnings
from dataclasses import dataclass
from typing import Any

import litellm

from src.config.settings import settings
from src.cost.ledger import (
    cost_from_litellm_response,
    make_external_id,
    record_llm_usage_event,
    tokens_from_openai_usage,
)
from src.llm.langfuse_tracing import record_litellm_span_usage, trace_litellm_call
from src.llm.tracked_completion import request_payload_chars

# Default timeout (seconds) per completion — matches legacy context_manager value.
AUXILIARY_COMPLETION_DEFAULT_TIMEOUT = 120


@dataclass(frozen=True, slots=True)
class AuxiliaryCompletionResult:
    """Normalized outcome of a single completion call."""

    text: str
    truncated: bool


def _record_auxiliary_usage(response: object, *, model: str) -> None:
    usage = getattr(response, "usage", None)
    tokens = tokens_from_openai_usage(usage)
    call_id = getattr(response, "id", None) or make_external_id(
        "auxiliary", model, tokens["input_tokens"], tokens["output_tokens"]
    )
    record_llm_usage_event(
        origin="auxiliary",
        external_id=str(call_id),
        model=model,
        input_tokens=tokens["input_tokens"],
        cached_input_tokens=tokens["cached_input_tokens"],
        cache_write_tokens=tokens["cache_write_tokens"],
        output_tokens=tokens["output_tokens"],
        cost_usd=cost_from_litellm_response(response),
        cost_source="other",
        entrypoint="auxiliary",
        app_name="auxiliary",
        person="Unattributed",
    )


def _litellm_model_for_auxiliary(model: str) -> str:
    """Model string routed through the OpenAI-compatible proxy."""
    m = model.strip()
    if "/" in m:
        return m
    return f"openai/{m}"


def _litellm_message_text(response: object) -> str:
    content = getattr(
        getattr(getattr(response, "choices", [None])[0], "message", None),
        "content",
        None,
    )
    return (content or "").strip()


def _litellm_completion_kwargs(
    *,
    model: str,
    messages: list[dict[str, Any]],
    temperature: float,
    max_tokens: int,
    timeout: float,
) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "model": _litellm_model_for_auxiliary(model),
        "messages": messages,
        "temperature": temperature,
        "timeout": timeout,
        "max_tokens": max_tokens,
        # Auxiliary completions are internal maintenance calls (context
        # summarization, session naming, etc.). They do not need LiteLLM
        # callback telemetry, and those async callback workers have timed
        # out in production when a large context-overflow summarization
        # triggered Langfuse/LiteLLM logging. `no-log` is a LiteLLM admin
        # control that skips success/failure callbacks for this request
        # while preserving the actual completion call.
        "no-log": True,
    }
    base = settings.OPENAI_BASE_URL
    if base:
        kwargs["api_base"] = base
    if settings.OPENAI_API_KEY:
        kwargs["api_key"] = settings.OPENAI_API_KEY
    cf_headers = settings.litellm_cloudflare_headers
    if cf_headers:
        kwargs["extra_headers"] = cf_headers
    return kwargs


def auxiliary_completion_result(
    *,
    model: str,
    messages: list[dict[str, Any]],
    temperature: float,
    max_tokens: int = 8192,
    timeout: float = AUXILIARY_COMPLETION_DEFAULT_TIMEOUT,
) -> AuxiliaryCompletionResult:
    """Return assistant text and whether the model hit a length limit."""
    kwargs = _litellm_completion_kwargs(
        model=model,
        messages=messages,
        temperature=temperature,
        max_tokens=max_tokens,
        timeout=timeout,
    )
    request_chars = request_payload_chars(kwargs)
    with trace_litellm_call(
        operation="auxiliary_completion",
        model=str(kwargs["model"]),
        origin="auxiliary",
        request_chars=request_chars,
    ) as span:
        try:
            with warnings.catch_warnings():
                warnings.filterwarnings(
                    "ignore",
                    message=".*serialized value may not be as expected.*",
                    category=UserWarning,
                )
                warnings.filterwarnings(
                    "ignore",
                    category=UserWarning,
                    module="pydantic.main",
                )
                response = litellm.completion(**kwargs)
        except Exception as exc:
            record_litellm_span_usage(span, input_tokens=0, output_tokens=0, error=exc)
            raise
        tokens = tokens_from_openai_usage(getattr(response, "usage", None))
        record_litellm_span_usage(
            span,
            input_tokens=tokens["input_tokens"],
            output_tokens=tokens["output_tokens"],
        )
    choice0 = getattr(response, "choices", [None])[0]
    finish = getattr(choice0, "finish_reason", None) if choice0 else None
    truncated = finish == "length"
    _record_auxiliary_usage(response, model=kwargs["model"])
    return AuxiliaryCompletionResult(
        text=_litellm_message_text(response),
        truncated=truncated,
    )


def auxiliary_completion_content(
    *,
    model: str,
    messages: list[dict[str, Any]],
    temperature: float,
    max_tokens: int = 8192,
    timeout: float = AUXILIARY_COMPLETION_DEFAULT_TIMEOUT,
) -> str:
    """Run a synchronous chat completion; return assistant text only."""
    return auxiliary_completion_result(
        model=model,
        messages=messages,
        temperature=temperature,
        max_tokens=max_tokens,
        timeout=timeout,
    ).text


async def auxiliary_acompletion_content(
    *,
    model: str,
    messages: list[dict[str, Any]],
    temperature: float,
    max_tokens: int = 8192,
    timeout: float = AUXILIARY_COMPLETION_DEFAULT_TIMEOUT,
) -> str:
    """Async chat completion; return assistant text only."""
    kwargs = _litellm_completion_kwargs(
        model=model,
        messages=messages,
        temperature=temperature,
        max_tokens=max_tokens,
        timeout=timeout,
    )
    request_chars = request_payload_chars(kwargs)
    with trace_litellm_call(
        operation="auxiliary_acompletion",
        model=str(kwargs["model"]),
        origin="auxiliary",
        request_chars=request_chars,
    ) as span:
        try:
            with warnings.catch_warnings():
                warnings.filterwarnings(
                    "ignore",
                    message=".*serialized value may not be as expected.*",
                    category=UserWarning,
                )
                warnings.filterwarnings(
                    "ignore",
                    category=UserWarning,
                    module="pydantic.main",
                )
                response = await litellm.acompletion(**kwargs)
        except Exception as exc:
            record_litellm_span_usage(span, input_tokens=0, output_tokens=0, error=exc)
            raise
        tokens = tokens_from_openai_usage(getattr(response, "usage", None))
        record_litellm_span_usage(
            span,
            input_tokens=tokens["input_tokens"],
            output_tokens=tokens["output_tokens"],
        )
    await asyncio.to_thread(_record_auxiliary_usage, response, model=kwargs["model"])
    return _litellm_message_text(response)
