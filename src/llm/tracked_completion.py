"""LiteLLM completion/embedding wrappers that record usage to the ledger.

Proxy-side Langfuse logging
---------------------------
``no_log=True`` (the default) passes LiteLLM's ``no-log`` control so the
proxy skips its Langfuse success/failure callbacks for these calls. All
callers of this module are internal/maintenance paths (Slack proactive
classify, RAG queries, memory embeddings) whose usage is already recorded
in the cost ledger; the proxy's async Langfuse logging workers have timed
out in production on large payloads (see ``src.llm.auxiliary_completion``),
and embedding batches (``CORE_BRAIN_EMBEDDING_BATCH_SIZE`` messages per
call) are exactly that shape. Pass ``no_log=False`` to opt back into
proxy-side Langfuse tracing for a specific call.
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

import litellm

from src.cost.ledger import (
    cost_from_litellm_response,
    make_external_id,
    record_llm_usage_event,
    tokens_from_openai_usage,
)
from src.llm.langfuse_tracing import record_litellm_span_usage, trace_litellm_call


def request_payload_chars(kwargs: dict[str, Any]) -> int:
    """Approximate request payload size in characters (messages or input)."""
    total = 0
    messages = kwargs.get("messages")
    if isinstance(messages, list):
        for message in messages:
            if not isinstance(message, dict):
                continue
            content = message.get("content")
            if isinstance(content, str):
                total += len(content)
            elif isinstance(content, list):
                for part in content:
                    if isinstance(part, dict):
                        text = part.get("text")
                        if isinstance(text, str):
                            total += len(text)
    inputs = kwargs.get("input")
    if isinstance(inputs, str):
        total += len(inputs)
    elif isinstance(inputs, list):
        total += sum(len(item) for item in inputs if isinstance(item, str))
    return total


def _record_response(
    *,
    response: object,
    origin: str,
    model: str,
    cost_source: str | None = None,
    entrypoint: str | None = None,
    app_name: str | None = None,
    session_id: str | None = None,
    user_email: str | None = None,
    person: str | None = None,
    workflow: str | None = None,
    job_id: str | None = None,
    external_id: str | None = None,
) -> None:
    usage = getattr(response, "usage", None)
    tokens = tokens_from_openai_usage(usage)
    call_id = (
        external_id
        or getattr(response, "id", None)
        or make_external_id(origin, model, uuid.uuid4().hex)
    )
    record_llm_usage_event(
        origin=origin,
        external_id=str(call_id),
        model=model,
        input_tokens=tokens["input_tokens"],
        cached_input_tokens=tokens["cached_input_tokens"],
        cache_write_tokens=tokens["cache_write_tokens"],
        output_tokens=tokens["output_tokens"],
        cost_usd=cost_from_litellm_response(response),
        app_name=app_name,
        session_id=session_id,
        user_email=user_email,
        person=person,
        cost_source=cost_source,
        workflow=workflow,
        job_id=job_id,
        entrypoint=entrypoint or origin,
    )


def tracked_completion(
    *,
    origin: str = "direct",
    cost_source: str | None = None,
    entrypoint: str | None = None,
    app_name: str | None = None,
    session_id: str | None = None,
    user_email: str | None = None,
    person: str | None = None,
    workflow: str | None = None,
    job_id: str | None = None,
    no_log: bool = True,
    **kwargs: Any,
) -> Any:
    """``litellm.completion`` + ledger write.

    ``no_log=True`` (default) skips proxy-side Langfuse logging; see module
    docstring.
    """
    if no_log:
        kwargs.setdefault("no-log", True)
    model = str(kwargs.get("model") or "unknown")
    # Compute payload size once — iterating a large embedding batch or
    # message list twice per call is measurable (review finding).
    request_chars = request_payload_chars(kwargs)
    with trace_litellm_call(
        operation="completion",
        model=model,
        origin=origin,
        request_chars=request_chars,
    ) as span:
        try:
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
    _record_response(
        response=response,
        origin=origin,
        model=model,
        cost_source=cost_source,
        entrypoint=entrypoint,
        app_name=app_name,
        session_id=session_id,
        user_email=user_email,
        person=person,
        workflow=workflow,
        job_id=job_id,
    )
    return response


async def tracked_acompletion(
    *,
    origin: str = "direct",
    cost_source: str | None = None,
    entrypoint: str | None = None,
    app_name: str | None = None,
    session_id: str | None = None,
    user_email: str | None = None,
    person: str | None = None,
    workflow: str | None = None,
    job_id: str | None = None,
    no_log: bool = True,
    **kwargs: Any,
) -> Any:
    """``litellm.acompletion`` + ledger write.

    ``no_log=True`` (default) skips proxy-side Langfuse logging; see module
    docstring.
    """
    if no_log:
        kwargs.setdefault("no-log", True)
    model = str(kwargs.get("model") or "unknown")
    request_chars = request_payload_chars(kwargs)
    with trace_litellm_call(
        operation="acompletion",
        model=model,
        origin=origin,
        request_chars=request_chars,
    ) as span:
        try:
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
    await asyncio.to_thread(
        _record_response,
        response=response,
        origin=origin,
        model=model,
        cost_source=cost_source,
        entrypoint=entrypoint,
        app_name=app_name,
        session_id=session_id,
        user_email=user_email,
        person=person,
        workflow=workflow,
        job_id=job_id,
    )
    return response


async def tracked_aembedding(
    *,
    origin: str = "embedding",
    cost_source: str | None = "other",
    entrypoint: str | None = "embedding",
    app_name: str | None = None,
    no_log: bool = True,
    **kwargs: Any,
) -> Any:
    """``litellm.aembedding`` + ledger write (token totals when available).

    ``no_log=True`` (default) skips proxy-side Langfuse logging; embedding
    batches carry large input payloads (see module docstring).
    """
    if no_log:
        kwargs.setdefault("no-log", True)
    model = str(kwargs.get("model") or "unknown")
    request_chars = request_payload_chars(kwargs)
    usage = None
    with trace_litellm_call(
        operation="aembedding",
        model=model,
        origin=origin,
        request_chars=request_chars,
    ) as span:
        try:
            response = await litellm.aembedding(**kwargs)
        except Exception as exc:
            record_litellm_span_usage(span, input_tokens=0, output_tokens=0, error=exc)
            raise
        usage = getattr(response, "usage", None)
        span_tokens = tokens_from_openai_usage(usage)
        # Embeddings often only expose total_tokens.
        total = 0
        if usage is not None:
            raw = (
                usage.get("total_tokens")
                if isinstance(usage, dict)
                else getattr(usage, "total_tokens", None)
            )
            try:
                total = max(0, int(raw or 0))
            except (TypeError, ValueError):
                total = 0
        if span_tokens["input_tokens"] <= 0 and total > 0:
            span_tokens["input_tokens"] = total
        record_litellm_span_usage(
            span,
            input_tokens=span_tokens["input_tokens"],
            output_tokens=0,
        )
    tokens = tokens_from_openai_usage(usage)
    if tokens["input_tokens"] <= 0 and total > 0:
        tokens["input_tokens"] = total
    call_id = getattr(response, "id", None) or make_external_id(
        origin, model, uuid.uuid4().hex
    )
    await asyncio.to_thread(
        record_llm_usage_event,
        origin=origin,
        external_id=str(call_id),
        model=model,
        input_tokens=tokens["input_tokens"],
        cached_input_tokens=tokens["cached_input_tokens"],
        cache_write_tokens=tokens["cache_write_tokens"],
        output_tokens=tokens["output_tokens"],
        cost_usd=cost_from_litellm_response(response),
        app_name=app_name,
        cost_source=cost_source,
        entrypoint=entrypoint,
    )
    return response
