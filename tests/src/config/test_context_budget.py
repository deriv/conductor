"""Tests for the input-token budget arithmetic in src/config/context_budget.py.

Regression coverage for the production incident where ``spec_coder_agent`` sent
prompts of 992,341 → 995,670 → 996,805 → 998,149 tokens to a 1,000,000-token
model and the next call was rejected with an unrecoverable HTTP 400.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

import pytest  # noqa: E402

from src.config.context_budget import (  # noqa: E402
    normalize_model_id,
    resolve_effective_limit,
    resolve_hard_input_ceiling,
    resolve_input_token_ceiling,
    resolve_model_context_window,
)
from src.config.settings import settings  # noqa: E402

SONNET_WINDOW = 1_000_000
OPUS_4_8_WINDOW = 1_000_000


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("openai/claude-sonnet-5", "claude-sonnet-5"),
        ("claude-sonnet-5", "claude-sonnet-5"),
        ("anthropic/claude-haiku-4-5", "claude-haiku-4-5"),
        ("  openai/claude-sonnet-5  ", "claude-sonnet-5"),
        (None, ""),
        ("", ""),
    ],
)
def test_normalize_model_id_strips_provider_prefix(
    raw: str | None, expected: str
) -> None:
    assert normalize_model_id(raw) == expected  # nosec


def test_known_model_window() -> None:
    assert resolve_model_context_window("openai/code-junkie") == SONNET_WINDOW  # nosec
    assert resolve_model_context_window("openai/claude-sonnet-5") == SONNET_WINDOW  # nosec
    assert resolve_model_context_window("openai/grok-4.5") == 500_000  # nosec
    assert resolve_model_context_window("openai/grok-4.6") == 500_000  # nosec


def test_code_junkie_review_budget_does_not_summarize_at_36k(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reviewer prompts need their configured 150k budget, not the unknown-model fallback."""
    monkeypatch.setattr(settings, "CONTEXT_BUDGET_SAFETY_MARGIN_TOKENS", 32_000)
    assert (
        resolve_effective_limit(
            max_context_tokens=150_000,
            model="openai/code-junkie",
            max_output_tokens=128_000,
        )
        == 135_000
    )


def test_opus_4_8_window_supports_the_spec_agent_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Opus 4.8 must not fall back to a 200k window in long Spec runs."""
    monkeypatch.setattr(settings, "CONTEXT_BUDGET_SAFETY_MARGIN_TOKENS", 32_000)

    assert resolve_model_context_window("openai/claude-opus-4-8") == OPUS_4_8_WINDOW  # nosec
    assert (
        resolve_hard_input_ceiling(
            max_context_tokens=600_000,
            model="openai/claude-opus-4-8",
            max_output_tokens=128_000,
        )
        == 600_000
    )
    assert (
        resolve_effective_limit(
            max_context_tokens=600_000,
            model="openai/claude-opus-4-8",
            max_output_tokens=128_000,
        )
        == 540_000
    )


def test_unknown_model_falls_back_to_smallest_window() -> None:
    """An unrecognised model must degrade to extra summarization, not a 400."""
    window = resolve_model_context_window("openai/some-future-model")
    assert window == 200_000  # nosec
    assert window < SONNET_WINDOW  # nosec


def test_settings_override_wins_over_builtin_table(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        settings, "MODEL_CONTEXT_WINDOWS", {"claude-sonnet-5": 400_000}, raising=False
    )
    assert resolve_model_context_window("claude-sonnet-5") == 400_000  # nosec


def test_input_ceiling_subtracts_output_reservation_and_margin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "CONTEXT_BUDGET_SAFETY_MARGIN_TOKENS", 32_000)
    ceiling = resolve_input_token_ceiling("claude-sonnet-5", 128_000)
    assert ceiling == SONNET_WINDOW - 128_000 - 32_000  # nosec


def test_input_ceiling_survives_pathological_reservation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A reservation larger than the window must not yield a non-positive limit."""
    monkeypatch.setattr(settings, "CONTEXT_BUDGET_SAFETY_MARGIN_TOKENS", 0)
    ceiling = resolve_input_token_ceiling("claude-sonnet-5", 5_000_000)
    assert ceiling > 0  # nosec


def test_hard_ceiling_caps_a_limit_set_to_the_model_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The exact production misconfiguration: configured limit == window.

    ``max_context_tokens`` was 1,000,000 and was treated as the hard ceiling, so
    the short-circuit gate in ``_enforce_post_summarization_budget`` let a ~998k
    prompt through. The wall must come from the model instead.
    """
    monkeypatch.setattr(settings, "CONTEXT_BUDGET_SAFETY_MARGIN_TOKENS", 32_000)
    ceiling = resolve_hard_input_ceiling(
        max_context_tokens=SONNET_WINDOW,
        model="openai/claude-sonnet-5",
        max_output_tokens=128_000,
    )
    assert ceiling == 840_000  # nosec
    assert ceiling < SONNET_WINDOW  # nosec


def test_hard_ceiling_respects_a_stricter_configured_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A conservatively configured agent keeps its own, stricter wall."""
    monkeypatch.setattr(settings, "CONTEXT_BUDGET_SAFETY_MARGIN_TOKENS", 32_000)
    assert resolve_hard_input_ceiling(50_000, "claude-sonnet-5", 32_678) == 50_000  # nosec


def test_effective_limit_is_ninety_percent_of_the_hard_ceiling(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Preserves context_manager's 10% headroom, measured against the real wall."""
    monkeypatch.setattr(settings, "CONTEXT_BUDGET_SAFETY_MARGIN_TOKENS", 32_000)
    limit = resolve_effective_limit(SONNET_WINDOW, "claude-sonnet-5", 128_000)
    assert limit == 756_000  # nosec — 0.9 x 840_000
    assert limit < int(SONNET_WINDOW * 0.9)  # nosec — stricter than the old rule


def test_permitted_worst_case_request_fits_the_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The property that makes the incident unreachable by configuration.

    The largest prompt that can survive the hard-ceiling gate, plus the reserved
    output, must fit inside the provider's window.
    """
    monkeypatch.setattr(settings, "CONTEXT_BUDGET_SAFETY_MARGIN_TOKENS", 32_000)
    max_output = 128_000
    ceiling = resolve_hard_input_ceiling(SONNET_WINDOW, "claude-sonnet-5", max_output)
    assert ceiling + max_output <= SONNET_WINDOW  # nosec


@pytest.mark.parametrize("observed_prompt", [992_341, 995_670, 996_805, 998_149])
def test_observed_incident_prompts_are_now_rejected(
    observed_prompt: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every prompt size seen in the incident must now be caught.

    Over the trigger (so summarization runs) *and* over the hard ceiling (so the
    request is never shipped as-is if summarization cannot shrink it).
    """
    monkeypatch.setattr(settings, "CONTEXT_BUDGET_SAFETY_MARGIN_TOKENS", 32_000)
    assert observed_prompt > resolve_effective_limit(
        SONNET_WINDOW, "claude-sonnet-5", 128_000
    )  # nosec
    assert observed_prompt > resolve_hard_input_ceiling(
        SONNET_WINDOW, "claude-sonnet-5", 128_000
    )  # nosec


def test_agent_tuned_below_its_window_keeps_its_trigger(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A conservatively configured agent must not be loosened by this change."""
    monkeypatch.setattr(settings, "CONTEXT_BUDGET_SAFETY_MARGIN_TOKENS", 32_000)
    limit = resolve_effective_limit(
        max_context_tokens=150_000,
        model="claude-sonnet-5",
        max_output_tokens=32_678,
    )
    assert limit == 135_000  # nosec — unchanged 0.9 x 150_000


GROK_PRICE_THRESHOLD = 200_000
GROK_SHORT_HARD = GROK_PRICE_THRESHOLD - 1  # exclusive of the 2x band
GROK_SHORT_TRIGGER = int(GROK_SHORT_HARD * 0.9)


@pytest.mark.parametrize("model", ["grok-4.6", "openai/grok-4.6", "grok-4.5"])
def test_grok_stays_below_the_200k_price_cliff(
    model: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Grok's 500k window is not the cost wall — 200k whole-request 2x is."""
    monkeypatch.setattr(settings, "CONTEXT_BUDGET_SAFETY_MARGIN_TOKENS", 32_000)
    monkeypatch.setattr(settings, "GROK_SHORT_CONTEXT_MAX_PROMPT_TOKENS", 200_000)
    hard = resolve_hard_input_ceiling(
        max_context_tokens=1_000_000,
        model=model,
        max_output_tokens=128_000,
    )
    trigger = resolve_effective_limit(1_000_000, model, 128_000)
    assert hard == GROK_SHORT_HARD  # nosec
    assert hard < GROK_PRICE_THRESHOLD  # nosec
    assert trigger == GROK_SHORT_TRIGGER  # nosec
    assert trigger < GROK_PRICE_THRESHOLD  # nosec


def test_grok_price_cap_respects_a_stricter_agent_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "CONTEXT_BUDGET_SAFETY_MARGIN_TOKENS", 32_000)
    monkeypatch.setattr(settings, "GROK_SHORT_CONTEXT_MAX_PROMPT_TOKENS", 200_000)
    assert resolve_hard_input_ceiling(50_000, "grok-4.6", 128_000) == 50_000  # nosec


def test_grok_price_cap_can_be_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "CONTEXT_BUDGET_SAFETY_MARGIN_TOKENS", 32_000)
    monkeypatch.setattr(settings, "GROK_SHORT_CONTEXT_MAX_PROMPT_TOKENS", 0)
    # 500k window - 128k output - 32k margin = 340k
    assert resolve_hard_input_ceiling(600_000, "grok-4.6", 128_000) == 340_000  # nosec


def test_non_grok_models_are_not_price_capped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "CONTEXT_BUDGET_SAFETY_MARGIN_TOKENS", 32_000)
    monkeypatch.setattr(settings, "GROK_SHORT_CONTEXT_MAX_PROMPT_TOKENS", 200_000)
    assert resolve_hard_input_ceiling(600_000, "claude-opus-4-8", 128_000) == 600_000  # nosec
