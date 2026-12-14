"""Agent-side Langfuse tracing for direct (non-ADK) LiteLLM calls.

Why this exists
---------------
Direct LiteLLM calls (``src.llm.tracked_completion`` /
``src.llm.auxiliary_completion``) skip proxy-side Langfuse logging via
``no-log`` — the proxy's async logging workers timed out in production on
large payloads. They also bypass the ADK, so the OpenInference ADK
instrumentation never sees them. Without agent-side spans, these calls
(context summarization, session naming, embeddings, RAG, classify) are
invisible in Langfuse.

This module traces them **metadata-only**: model, origin, payload size, and
token counts — never prompt or completion text — so the large-payload
serialization cost that motivated ``no-log`` does not come back. Spans are
generations, so they feed Langfuse latency/error alerts directly.

Everything here is fail-open: when telemetry is disabled, uninitialized, or
the SDK misbehaves, calls proceed untraced.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from src.config.settings import settings
from src.logging import get_logger
from src.telemetry import telemetry_active

logger = get_logger(__name__)


def _enabled() -> bool:
    return settings.LANGFUSE_TRACE_LITELLM_CALLS and telemetry_active()


@contextmanager
def trace_litellm_call(
    *,
    operation: str,
    model: str,
    origin: str,
    request_chars: int,
) -> Iterator[Any | None]:
    """Wrap one LiteLLM call in a metadata-only Langfuse generation span.

    Yields the observation (or None when tracing is off/unavailable) so the
    caller can attach token usage after the response arrives. The wrapped
    call's own exceptions propagate unchanged.
    """
    if not _enabled():
        yield None
        return
    try:
        from langfuse import get_client  # noqa: PLC0415 — only when active

        cm = get_client().start_as_current_observation(
            name=f"litellm.{operation}",
            as_type="generation",
            model=model,
            metadata={
                "origin": origin,
                "request_chars": request_chars,
                "proxy_logging": "no-log",
            },
        )
    except Exception as exc:  # pylint: disable=broad-except — fail open
        logger.warning("langfuse_litellm_trace_start_failed", error=str(exc))
        yield None
        return
    with cm as observation:
        yield observation


def record_litellm_span_usage(
    observation: Any | None,
    *,
    input_tokens: int,
    output_tokens: int,
    error: Exception | None = None,
) -> None:
    """Attach token usage / error state to an open span (best effort)."""
    if observation is None:
        return
    try:
        update: dict[str, Any] = {
            "usage_details": {
                "input": max(0, int(input_tokens)),
                "output": max(0, int(output_tokens)),
                "total": max(0, int(input_tokens)) + max(0, int(output_tokens)),
            },
            "metadata": {"success": error is None},
        }
        if error is not None:
            update["level"] = "ERROR"
            update["status_message"] = type(error).__name__
        observation.update(**update)
    except Exception as exc:  # pylint: disable=broad-except — fail open
        logger.debug("langfuse_litellm_span_update_failed", error=str(exc))
