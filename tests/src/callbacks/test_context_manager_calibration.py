"""Tests for the billed-usage calibration feedback loop in the context guard.

Pins the incident where the guard's tokenizer estimate reported 723k for a
prompt the provider billed at ~997k against a 1M window: preventive
summarization never fired (72% "looks safe") and the session was rejected at
99.7% of the window.  The guard now records, per model call, the estimate it
acted on and — via the plugin's after-model hook — the provider's billed
prompt size, and scales the next call's estimate by billed/estimated.
"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

import pytest  # noqa: E402
from google.adk.agents.callback_context import CallbackContext  # noqa: E402
from google.adk.models.llm_request import LlmRequest  # noqa: E402
from google.adk.models.llm_response import LlmResponse  # noqa: E402
from google.genai import types  # noqa: E402

from src.callbacks.context_manager import (  # noqa: E402
    _CALIBRATION_DRIFT_STATE_KEY,
    _CALIBRATION_DRIFT_WARN_RATIO,
    _CALIBRATION_MAX_RATIO,
    _CALIBRATION_MIN_ESTIMATED_TOKENS,
    _LAST_BILLED_PROMPT_STATE_KEY,
    _LAST_ESTIMATED_PROMPT_STATE_KEY,
    count_tokens,
    last_billed_prompt_tokens,
    make_handle_context_length_async,
    prompt_calibration_ratio,
    record_billed_prompt_tokens,
    warn_on_calibration_drift,
)
from src.config.settings import settings  # noqa: E402
from src.plugins.context_summarization import ContextSummarizationPlugin  # noqa: E402

MODEL = "openai/claude-sonnet-5"
SONNET_WINDOW = 1_000_000


def _ctx(state: dict | None = None) -> MagicMock:
    ctx = MagicMock(spec=CallbackContext)
    ctx.agent_name = "issue_to_pr_agent"
    ctx.state = state if state is not None else {}
    return ctx


def _request(*, message_count: int, tokens_per_message: int) -> LlmRequest:
    filler = "token " * tokens_per_message
    return LlmRequest(
        model=MODEL,
        contents=[
            types.Content(
                role="user" if i % 2 == 0 else "model",
                parts=[types.Part(text=f"{i} {filler}")],
            )
            for i in range(message_count)
        ],
        config=types.GenerateContentConfig(system_instruction="You are helpful."),
    )


def _response_with_prompt_tokens(prompt_tokens: int) -> LlmResponse:
    return LlmResponse(
        content=types.Content(role="model", parts=[types.Part(text="ok")]),
        usage_metadata=types.GenerateContentResponseUsageMetadata(
            prompt_token_count=prompt_tokens,
            candidates_token_count=10,
            total_token_count=prompt_tokens + 10,
        ),
    )


@pytest.fixture(autouse=True)
def _no_summarizer_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the summarization path offline and deterministic."""
    monkeypatch.setattr(
        "src.callbacks.context_manager._litellm_acompletion_content",
        lambda **_kwargs: (_ for _ in ()).throw(RuntimeError("offline")),
    )
    monkeypatch.setattr(settings, "CONTEXT_BUDGET_SAFETY_MARGIN_TOKENS", 32_000)


# ---------------------------------------------------------------------------
# record_billed_prompt_tokens / last_billed_prompt_tokens
# ---------------------------------------------------------------------------


class TestBilledPromptRecording:
    def test_records_prompt_token_count_into_state(self) -> None:
        state: dict = {}
        record_billed_prompt_tokens(_ctx(state), _response_with_prompt_tokens(996_832))
        assert state[_LAST_BILLED_PROMPT_STATE_KEY] == 996_832  # nosec
        assert last_billed_prompt_tokens(state) == 996_832  # nosec

    def test_ignores_missing_usage_metadata(self) -> None:
        state: dict = {}
        record_billed_prompt_tokens(
            _ctx(state),
            LlmResponse(
                content=types.Content(role="model", parts=[types.Part(text="ok")])
            ),
        )
        assert _LAST_BILLED_PROMPT_STATE_KEY not in state  # nosec

    @pytest.mark.parametrize("bad", [0, -5, True, "997000", None])
    def test_rejects_malformed_stored_values(self, bad: object) -> None:
        assert last_billed_prompt_tokens({_LAST_BILLED_PROMPT_STATE_KEY: bad}) is None  # nosec


@pytest.mark.asyncio
async def test_plugin_after_model_callback_records_billed_tokens() -> None:
    plugin = ContextSummarizationPlugin()
    state: dict = {}
    result = await plugin.after_model_callback(
        callback_context=_ctx(state),
        llm_response=_response_with_prompt_tokens(500_000),
    )
    assert result is None  # nosec — never overrides the response
    assert state[_LAST_BILLED_PROMPT_STATE_KEY] == 500_000  # nosec


# ---------------------------------------------------------------------------
# prompt_calibration_ratio
# ---------------------------------------------------------------------------


class TestCalibrationRatio:
    def test_no_data_means_no_adjustment(self) -> None:
        assert prompt_calibration_ratio({}) == 1.0  # nosec

    def test_billed_above_estimate_scales_up(self) -> None:
        state = {
            _LAST_ESTIMATED_PROMPT_STATE_KEY: 723_000,
            _LAST_BILLED_PROMPT_STATE_KEY: 997_000,
        }
        ratio = prompt_calibration_ratio(state)
        assert ratio == pytest.approx(997_000 / 723_000)  # nosec

    def test_billed_below_estimate_never_loosens_the_guard(self) -> None:
        state = {
            _LAST_ESTIMATED_PROMPT_STATE_KEY: 500_000,
            _LAST_BILLED_PROMPT_STATE_KEY: 400_000,
        }
        assert prompt_calibration_ratio(state) == 1.0  # nosec

    def test_tiny_estimate_is_ignored(self) -> None:
        """Fixed request framing dominates small prompts; don't calibrate on it."""
        state = {
            _LAST_ESTIMATED_PROMPT_STATE_KEY: _CALIBRATION_MIN_ESTIMATED_TOKENS - 1,
            _LAST_BILLED_PROMPT_STATE_KEY: 50_000,
        }
        assert prompt_calibration_ratio(state) == 1.0  # nosec

    def test_ratio_is_capped(self) -> None:
        state = {
            _LAST_ESTIMATED_PROMPT_STATE_KEY: 100_000,
            _LAST_BILLED_PROMPT_STATE_KEY: 10_000_000,
        }
        assert prompt_calibration_ratio(state) == _CALIBRATION_MAX_RATIO  # nosec


# ---------------------------------------------------------------------------
# End-to-end: the guard acts on the calibrated total
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_guard_fires_on_calibrated_overflow_that_raw_estimate_misses() -> None:
    """The incident shape: measured under the limit, billed reality over it.

    max_output=128k + 32k margin against a 1M window puts the summarization
    trigger at 756k.  The request measures ~600k estimator tokens — under the
    trigger — but the previous call was billed at 1.5x its estimate, so the
    calibrated total is ~900k and the guard must summarize.
    """
    handler = make_handle_context_length_async(
        domain_hints="file paths",
        max_context_tokens=SONNET_WINDOW,
        max_output_tokens=128_000,
    )

    control_state: dict = {}
    control = _request(message_count=110, tokens_per_message=5_000)
    measured = count_tokens(control.contents)
    assert measured < 756_000  # nosec — under the trigger uncalibrated
    await handler(_ctx(control_state), control)
    control_len = len(control.contents)

    calibrated_state: dict = {
        _LAST_ESTIMATED_PROMPT_STATE_KEY: 400_000,
        _LAST_BILLED_PROMPT_STATE_KEY: 600_000,  # ratio 1.5x
    }
    request = _request(message_count=110, tokens_per_message=5_000)
    await handler(_ctx(calibrated_state), request)

    assert len(control.contents) == control_len  # nosec — raw estimate passed
    assert len(request.contents) < control_len  # nosec — calibration tipped it over


@pytest.mark.asyncio
async def test_handler_records_the_estimate_it_acted_on() -> None:
    """A within-limits call must persist its estimate for the next ratio."""
    handler = make_handle_context_length_async(
        domain_hints="file paths",
        max_context_tokens=SONNET_WINDOW,
        max_output_tokens=128_000,
    )
    state: dict = {}
    request = _request(message_count=6, tokens_per_message=50)

    await handler(_ctx(state), request)

    recorded = state.get(_LAST_ESTIMATED_PROMPT_STATE_KEY)
    assert isinstance(recorded, int)  # nosec
    assert recorded > 0  # nosec
    expected = count_tokens(request.contents) + count_tokens(
        request.config.system_instruction
    )
    assert recorded == expected  # nosec


# ---------------------------------------------------------------------------
# warn_on_calibration_drift
# ---------------------------------------------------------------------------


def _drifted_state(ratio_hint: tuple[int, int] = (400_000, 700_000)) -> dict:
    """A state whose billed/estimated pair implies a 1.75x ratio by default."""
    estimated, billed = ratio_hint
    return {
        _LAST_ESTIMATED_PROMPT_STATE_KEY: estimated,
        _LAST_BILLED_PROMPT_STATE_KEY: billed,
    }


class TestCalibrationDriftWarning:
    def test_drift_warns_once_and_sets_episode_flag(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        mock_logger = MagicMock()
        monkeypatch.setattr("src.callbacks.context_manager.logger", mock_logger)
        state = _drifted_state()

        warn_on_calibration_drift(state, 1.75, agent_name="spec_coder_agent")
        warn_on_calibration_drift(state, 1.75, agent_name="spec_coder_agent")

        assert state[_CALIBRATION_DRIFT_STATE_KEY] is True  # nosec
        mock_logger.warning.assert_called_once()
        assert (
            mock_logger.warning.call_args.args[0] == "contextmanager_calibration_drift"
        )  # nosec

    def test_recovery_logs_and_clears_the_flag(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        mock_logger = MagicMock()
        monkeypatch.setattr("src.callbacks.context_manager.logger", mock_logger)
        state = _drifted_state()
        warn_on_calibration_drift(state, 1.75, agent_name="spec_coder_agent")
        assert state[_CALIBRATION_DRIFT_STATE_KEY] is True  # nosec

        warn_on_calibration_drift(state, 1.1, agent_name="spec_coder_agent")

        assert state[_CALIBRATION_DRIFT_STATE_KEY] is False  # nosec
        mock_logger.info.assert_called_once()
        assert (
            mock_logger.info.call_args.args[0]
            == "contextmanager_calibration_drift_recovered"
        )  # nosec

    def test_ratio_at_threshold_is_not_drift(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        mock_logger = MagicMock()
        monkeypatch.setattr("src.callbacks.context_manager.logger", mock_logger)
        state = _drifted_state()

        warn_on_calibration_drift(
            state, _CALIBRATION_DRIFT_WARN_RATIO, agent_name="spec_coder_agent"
        )

        mock_logger.warning.assert_not_called()  # nosec
        assert _CALIBRATION_DRIFT_STATE_KEY not in state  # nosec

    def test_missing_data_is_neither_drift_nor_recovery(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A data gap must not flip the episode flag either way."""
        mock_logger = MagicMock()
        monkeypatch.setattr("src.callbacks.context_manager.logger", mock_logger)

        # Drift episode active, then a turn with no usable billed/estimate pair.
        state = _drifted_state()
        state[_CALIBRATION_DRIFT_STATE_KEY] = True
        del state[_LAST_BILLED_PROMPT_STATE_KEY]

        warn_on_calibration_drift(state, 1.0, agent_name="spec_coder_agent")

        assert state[_CALIBRATION_DRIFT_STATE_KEY] is True  # nosec — untouched
        mock_logger.info.assert_not_called()  # nosec
        mock_logger.warning.assert_not_called()  # nosec

    def test_tiny_estimate_turn_does_not_count_as_recovery(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        mock_logger = MagicMock()
        monkeypatch.setattr("src.callbacks.context_manager.logger", mock_logger)
        state = {
            _LAST_ESTIMATED_PROMPT_STATE_KEY: _CALIBRATION_MIN_ESTIMATED_TOKENS - 1,
            _LAST_BILLED_PROMPT_STATE_KEY: 900_000,
            _CALIBRATION_DRIFT_STATE_KEY: True,
        }

        warn_on_calibration_drift(state, 1.0, agent_name="spec_coder_agent")

        assert state[_CALIBRATION_DRIFT_STATE_KEY] is True  # nosec — untouched
        mock_logger.info.assert_not_called()  # nosec
