"""Anthropic prompt-cache injection must not ride along on Grok requests."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

import pytest  # noqa: E402

from src.config.model_factory import (  # noqa: E402
    _is_anthropic_claude_model,
    _litellm_prompt_cache_extra_body,
)
from src.config.settings import settings  # noqa: E402


def test_grok_is_not_treated_as_claude() -> None:
    assert _is_anthropic_claude_model("grok-4.6") is False  # nosec
    assert _is_anthropic_claude_model("openai/grok-4.6") is False  # nosec
    assert _is_anthropic_claude_model("claude-sonnet-5") is True  # nosec
    assert _is_anthropic_claude_model("openai/claude-sonnet-5") is True  # nosec


def test_prompt_cache_skipped_for_grok(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "LITELLM_ANTHROPIC_PROMPT_CACHE_ENABLED", True)
    assert _litellm_prompt_cache_extra_body("grok-4.6") is None  # nosec
    assert _litellm_prompt_cache_extra_body("openai/claude-sonnet-5") is not None  # nosec
