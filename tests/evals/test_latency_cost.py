"""Offline checks for eval latency, token and cost aggregation (no model calls)."""

import json
from types import SimpleNamespace

import pytest

from evals import common

RATES = {
    "claude-sonnet-5": {
        "input": 3.0,
        "cached_input": 0.3,
        "cache_write": 3.75,
        "output": 15.0,
    }
}


def _call(model="claude-sonnet-5", inp=1000, cached=0, write=0, out=200):
    return {
        "model": model,
        "input_tokens": inp,
        "cached_input_tokens": cached,
        "cache_write_tokens": write,
        "output_tokens": out,
    }


def test_usage_from_response_reads_tokens_and_model():
    usage = SimpleNamespace(
        prompt_token_count=1500,
        cached_content_token_count=500,
        candidates_token_count=120,
    )
    response = SimpleNamespace(usage_metadata=usage, model="openai/claude-sonnet-5")
    record = common.usage_from_response(SimpleNamespace(), response)
    assert record["model"] == "claude-sonnet-5"
    assert record["input_tokens"] == 1000
    assert record["cached_input_tokens"] == 500
    assert record["output_tokens"] == 120


def test_price_calls_uses_rates_file_per_million_tokens():
    cost, source = common.price_calls(
        [_call(inp=1_000_000, cached=1_000_000, write=0, out=100_000)], RATES
    )
    # 1M input * $3 + 1M cached * $0.30 + 0.1M output * $15
    assert cost == pytest.approx(3.0 + 0.3 + 1.5)
    assert source == "rates_file"


def test_price_calls_matches_provider_prefixed_model_names():
    cost, _ = common.price_calls([_call(model="openai/claude-sonnet-5")], RATES)
    assert cost is not None


def test_price_calls_never_guesses_unknown_models(monkeypatch):
    monkeypatch.setattr(common, "_litellm_rate", lambda model: None)
    assert common.price_calls([_call(model="mystery-alias")], RATES) == (
        None,
        "unavailable",
    )
    # One unpriced call makes the whole case unpriced.
    assert common.price_calls([_call(), _call(model="mystery-alias")], RATES)[0] is None
    assert common.price_calls([], RATES) == (None, "unavailable")


def test_price_calls_falls_back_to_litellm_cost_map(monkeypatch):
    monkeypatch.setattr(
        common,
        "_litellm_rate",
        lambda model: {
            "input": 1.0,
            "cached_input": 1.0,
            "cache_write": 1.0,
            "output": 2.0,
        },
    )
    cost, source = common.price_calls([_call(model="gpt-x", inp=1_000_000, out=0)], {})
    assert cost == pytest.approx(1.0)
    assert source == "litellm_cost_map"


def test_usage_fields_totals_tokens_across_calls():
    fields = common.usage_fields([_call(), _call(inp=500, out=50)], RATES)
    assert fields["model_calls"] == 2
    assert fields["models"] == ["claude-sonnet-5"]
    assert fields["tokens"]["input_tokens"] == 1500
    assert fields["tokens"]["output_tokens"] == 250
    assert fields["tokens"]["total"] == 1750
    assert fields["cost_usd"] is not None


def _item(seconds, cost, total=1000, error=None):
    return {
        "seconds": seconds,
        "error": error,
        "usage": {
            "tokens": {"total": total},
            "cost_usd": cost,
            "cost_source": "rates_file" if cost is not None else "unavailable",
        },
    }


def test_latency_cost_summary_median_p90_and_skips_errors():
    items = [_item(s, 0.01 * s) for s in range(1, 11)]
    items.append(_item(999, 99.0, error="TimeoutError: boom"))
    summary = common.latency_cost_summary(items)
    assert summary["cases"] == 10
    assert summary["latency_s"]["median"] == 5.5
    assert summary["latency_s"]["p90"] == 9
    assert summary["cost_usd"]["priced_cases"] == 10
    assert summary["cost_usd"]["total"] == pytest.approx(0.55)
    assert summary["cost_source"] == ["rates_file"]


def test_latency_cost_summary_reports_unpriced_cases_honestly():
    summary = common.latency_cost_summary([_item(2.0, None), _item(4.0, None)])
    assert summary["cost_usd"] == {
        "priced_cases": 0,
        "median": None,
        "mean": None,
        "total": None,
    }
    assert summary["cost_source"] == ["unavailable"]
    assert "n/a" in common.format_latency_cost("routing", summary)


def test_load_rates_reads_json(tmp_path):
    path = tmp_path / "rates.json"
    path.write_text(json.dumps(RATES))
    assert common.load_rates(str(path))["claude-sonnet-5"]["output"] == 15.0
    assert common.load_rates(None) == {}
