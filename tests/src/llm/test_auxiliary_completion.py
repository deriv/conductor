"""Tests for auxiliary LiteLLM completion routing."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.config.settings import Settings
from src.llm.auxiliary_completion import (
    auxiliary_acompletion_content,
    auxiliary_completion_result,
)


def _minimal_settings(**overrides: object) -> Settings:
    base: dict[str, object] = {
        "_env_file": None,
        "OPENAI_BASE_URL": "https://proxy.example/v1",
        "OPENAI_API_KEY": "sk-test",
    }
    base.update(overrides)
    return Settings(**base)


def _litellm_aux_settings() -> MagicMock:
    s = MagicMock(spec=Settings)
    s.OPENAI_BASE_URL = "https://proxy.example/v1"
    s.OPENAI_API_KEY = "sk-test"
    s.litellm_cloudflare_headers = {}
    return s


def test_fallback_models_list_bare_claude_proxy() -> None:
    s = _minimal_settings(
        BUSINESS_RULES_AGENT_FALLBACK_MODELS="claude-haiku-4-5",
    )
    assert s.fallback_models_list == ["openai/claude-haiku-4-5"]


def test_fallback_models_list_qualified_unchanged() -> None:
    s = _minimal_settings(
        BUSINESS_RULES_AGENT_FALLBACK_MODELS="openai/gemini-3.1-flash-lite",
    )
    assert s.fallback_models_list == ["openai/gemini-3.1-flash-lite"]


def test_fallback_models_list_bare_non_claude_openai_prefix() -> None:
    s = _minimal_settings(
        BUSINESS_RULES_AGENT_FALLBACK_MODELS="gemini-3.1-flash-lite",
    )
    assert s.fallback_models_list == ["openai/gemini-3.1-flash-lite"]


@pytest.mark.asyncio
async def test_auxiliary_acompletion_litellm_path() -> None:
    s = _litellm_aux_settings()
    fake = MagicMock()
    fake.choices = [
        MagicMock(message=MagicMock(content="  My Session  "), finish_reason="stop")
    ]

    with (
        patch("src.llm.auxiliary_completion.settings", s),
        patch(
            "src.llm.auxiliary_completion.litellm.acompletion", new_callable=AsyncMock
        ) as ac,
    ):
        ac.return_value = fake
        out = await auxiliary_acompletion_content(
            model="claude-haiku-4-5",
            messages=[{"role": "user", "content": "Title?"}],
            temperature=0.3,
            max_tokens=20,
        )
    assert out == "My Session"
    ac.assert_called_once()
    call_kw = ac.call_args.kwargs
    assert call_kw["model"] == "openai/claude-haiku-4-5"
    assert call_kw["api_base"] == "https://proxy.example/v1"
    assert call_kw["no-log"] is True


def test_auxiliary_completion_result_truncated_litellm() -> None:
    s = _litellm_aux_settings()
    fake = MagicMock()
    fake.choices = [
        MagicMock(message=MagicMock(content="part"), finish_reason="length")
    ]

    with (
        patch("src.llm.auxiliary_completion.settings", s),
        patch(
            "src.llm.auxiliary_completion.litellm.completion", return_value=fake
        ) as completion,
    ):
        r = auxiliary_completion_result(
            model="claude-haiku-4-5",
            messages=[{"role": "user", "content": "x"}],
            temperature=0.0,
            max_tokens=10,
        )
    assert r.text == "part"
    assert r.truncated is True
    assert completion.call_args.kwargs["no-log"] is True
