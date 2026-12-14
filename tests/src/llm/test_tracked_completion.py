"""Tests for tracked LiteLLM wrappers: no-log default and payload sizing."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.llm.tracked_completion import (
    request_payload_chars,
    tracked_acompletion,
    tracked_completion,
)


def _response() -> SimpleNamespace:
    return SimpleNamespace(
        id="resp-1",
        usage=SimpleNamespace(prompt_tokens=5, completion_tokens=2),
        choices=[SimpleNamespace(message=SimpleNamespace(content="hi"))],
    )


def _call_kwargs(mock: MagicMock) -> dict:
    return mock.call_args.kwargs


def test_no_log_default_true() -> None:
    with (
        patch(
            "src.llm.tracked_completion.litellm.completion",
            return_value=_response(),
        ) as completion,
        patch("src.llm.tracked_completion.record_llm_usage_event"),
    ):
        tracked_completion(
            origin="rag",
            model="openai/claude-haiku-4-5",
            messages=[{"role": "user", "content": "hello"}],
        )
    assert _call_kwargs(completion)["no-log"] is True


def test_no_log_opt_out() -> None:
    with (
        patch(
            "src.llm.tracked_completion.litellm.completion",
            return_value=_response(),
        ) as completion,
        patch("src.llm.tracked_completion.record_llm_usage_event"),
    ):
        tracked_completion(
            origin="rag",
            model="openai/claude-haiku-4-5",
            messages=[{"role": "user", "content": "hello"}],
            no_log=False,
        )
    assert "no-log" not in _call_kwargs(completion)


def test_explicit_no_log_kwarg_wins() -> None:
    with (
        patch(
            "src.llm.tracked_completion.litellm.completion",
            return_value=_response(),
        ) as completion,
        patch("src.llm.tracked_completion.record_llm_usage_event"),
    ):
        tracked_completion(
            origin="rag",
            model="openai/claude-haiku-4-5",
            messages=[{"role": "user", "content": "hello"}],
            **{"no-log": False},
        )
    assert _call_kwargs(completion)["no-log"] is False


def test_error_reraises() -> None:
    with patch(
        "src.llm.tracked_completion.litellm.completion",
        side_effect=RuntimeError("proxy down"),
    ):
        with pytest.raises(RuntimeError, match="proxy down"):
            tracked_completion(
                origin="rag",
                model="openai/claude-haiku-4-5",
                messages=[{"role": "user", "content": "hello"}],
            )


@pytest.mark.asyncio
async def test_tracked_acompletion_no_log() -> None:
    with (
        patch(
            "src.llm.tracked_completion.litellm.acompletion",
            new_callable=AsyncMock,
        ) as acompletion,
        patch("src.llm.tracked_completion.record_llm_usage_event"),
    ):
        acompletion.return_value = _response()
        out = await tracked_acompletion(
            origin="classify",
            model="openai/claude-haiku-4-5",
            messages=[{"role": "user", "content": "hi"}],
        )
    assert out is acompletion.return_value
    assert _call_kwargs(acompletion)["no-log"] is True


def test_request_payload_chars_messages() -> None:
    kwargs = {
        "messages": [
            {"role": "system", "content": "abc"},
            {
                "role": "user",
                "content": [{"type": "text", "text": "de"}, {"type": "image"}],
            },
        ]
    }
    assert request_payload_chars(kwargs) == 5


def test_request_payload_chars_embedding_input() -> None:
    assert request_payload_chars({"input": ["one", "two"]}) == 6
    assert request_payload_chars({"input": "single"}) == 6
    assert request_payload_chars({}) == 0


def test_payload_chars_computed_once_on_success() -> None:
    with (
        patch(
            "src.llm.tracked_completion.litellm.completion",
            return_value=_response(),
        ),
        patch("src.llm.tracked_completion.record_llm_usage_event"),
        patch(
            "src.llm.tracked_completion.request_payload_chars", return_value=5
        ) as chars,
    ):
        tracked_completion(
            origin="rag",
            model="openai/claude-haiku-4-5",
            messages=[{"role": "user", "content": "hello"}],
        )
    chars.assert_called_once()
