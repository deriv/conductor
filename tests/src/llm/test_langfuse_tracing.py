"""Tests for agent-side Langfuse tracing of direct LiteLLM calls."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

import src.llm.langfuse_tracing as lt


def test_yields_none_when_telemetry_inactive() -> None:
    with (
        patch.object(lt, "telemetry_active", return_value=False),
        patch("langfuse.get_client") as get_client,
    ):
        with lt.trace_litellm_call(
            operation="completion", model="m", origin="rag", request_chars=5
        ) as span:
            assert span is None
    get_client.assert_not_called()


def test_yields_none_when_setting_disabled() -> None:
    settings = MagicMock()
    settings.LANGFUSE_TRACE_LITELLM_CALLS = False
    with (
        patch.object(lt, "telemetry_active", return_value=True),
        patch.object(lt, "settings", settings),
        patch("langfuse.get_client") as get_client,
    ):
        with lt.trace_litellm_call(
            operation="completion", model="m", origin="rag", request_chars=5
        ) as span:
            assert span is None
    get_client.assert_not_called()


def test_creates_metadata_only_generation_span() -> None:
    settings = MagicMock()
    settings.LANGFUSE_TRACE_LITELLM_CALLS = True
    client = MagicMock()
    with (
        patch.object(lt, "telemetry_active", return_value=True),
        patch.object(lt, "settings", settings),
        patch("langfuse.get_client", return_value=client),
    ):
        with lt.trace_litellm_call(
            operation="completion",
            model="openai/claude-haiku-4-5",
            origin="rag",
            request_chars=42,
        ) as span:
            assert span is not None
    kwargs = client.start_as_current_observation.call_args.kwargs
    assert kwargs["as_type"] == "generation"
    assert kwargs["model"] == "openai/claude-haiku-4-5"
    assert kwargs["metadata"]["request_chars"] == 42
    assert "input" not in kwargs or kwargs.get("input") is None


def test_fail_open_when_sdk_raises() -> None:
    settings = MagicMock()
    settings.LANGFUSE_TRACE_LITELLM_CALLS = True
    with (
        patch.object(lt, "telemetry_active", return_value=True),
        patch.object(lt, "settings", settings),
        patch("langfuse.get_client", side_effect=RuntimeError("no keys")),
    ):
        with lt.trace_litellm_call(
            operation="completion", model="m", origin="rag", request_chars=5
        ) as span:
            assert span is None


def test_wrapped_exception_propagates() -> None:
    settings = MagicMock()
    settings.LANGFUSE_TRACE_LITELLM_CALLS = True
    client = MagicMock()
    with (
        patch.object(lt, "telemetry_active", return_value=True),
        patch.object(lt, "settings", settings),
        patch("langfuse.get_client", return_value=client),
    ):
        with pytest.raises(ValueError, match="boom"):
            with lt.trace_litellm_call(
                operation="completion", model="m", origin="rag", request_chars=5
            ):
                raise ValueError("boom")


def test_record_usage_updates_span() -> None:
    span = MagicMock()
    lt.record_litellm_span_usage(span, input_tokens=10, output_tokens=4)
    update = span.update.call_args.kwargs
    assert update["usage_details"] == {"input": 10, "output": 4, "total": 14}
    assert update["metadata"]["success"] is True


def test_record_usage_marks_error() -> None:
    span = MagicMock()
    lt.record_litellm_span_usage(
        span, input_tokens=0, output_tokens=0, error=ValueError("x")
    )
    update = span.update.call_args.kwargs
    assert update["level"] == "ERROR"
    assert update["metadata"]["success"] is False


def test_record_usage_none_span_is_noop() -> None:
    lt.record_litellm_span_usage(None, input_tokens=1, output_tokens=1)


@pytest.mark.asyncio
async def test_tracked_completion_traces_when_active() -> None:
    from types import SimpleNamespace

    from src.llm.tracked_completion import tracked_completion

    response = SimpleNamespace(
        id="resp-1",
        usage=SimpleNamespace(prompt_tokens=5, completion_tokens=2),
        choices=[SimpleNamespace(message=SimpleNamespace(content="hi"))],
    )
    settings = MagicMock()
    settings.LANGFUSE_TRACE_LITELLM_CALLS = True
    client = MagicMock()
    with (
        patch.object(lt, "telemetry_active", return_value=True),
        patch.object(lt, "settings", settings),
        patch("langfuse.get_client", return_value=client),
        patch("src.llm.tracked_completion.litellm.completion", return_value=response),
        patch("src.llm.tracked_completion.record_llm_usage_event"),
    ):
        tracked_completion(
            origin="rag",
            model="openai/claude-haiku-4-5",
            messages=[{"role": "user", "content": "hello"}],
        )
    client.start_as_current_observation.assert_called_once()
    span = client.start_as_current_observation.return_value.__enter__.return_value
    update = span.update.call_args.kwargs
    assert update["usage_details"] == {"input": 5, "output": 2, "total": 7}
