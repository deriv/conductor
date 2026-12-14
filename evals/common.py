"""Shared helpers for the offline evaluation runners.

The runners talk to a real model through the same LiteLLM proxy the agents use
(``OPENAI_BASE_URL`` / ``OPENAI_API_KEY``, or the ``LITELLM_*`` aliases). When no
endpoint is configured they print a SKIP line and exit 0 so CI stays green.
"""

from __future__ import annotations

import json
import math
import os
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
RESULTS_DIR = ROOT / "evals" / "results"

# Only model-access settings are copied from the env file. Service tokens
# (Slack, GitHub, Supabase, ...) stay out so an eval can never post anywhere.
_MODEL_ENV_KEYS = (
    "OPENAI_BASE_URL",
    "OPENAI_API_KEY",
    "LITELLM_BASE_URL",
    "LITELLM_API_KEY",
    "OPENAI_MODEL",
    "LITELLM_CF_CLIENT_ID",
    "LITELLM_CF_CLIENT_SECRET",
)

# Keep background services, telemetry and persistent memory off during evals.
_EVAL_ENV_OVERRIDES = {
    "ENABLE_LANGFUSE": "false",
    "ORG_SKILLS_SYNC_ENABLED": "false",
    "SPEC_AGENT_BUSINESS_CONTEXT_SYNC_ENABLED": "false",
    "QA_SKILLS_SYNC_ENABLED": "false",
    "CORE_AUTOMATION_SUPABASE_URL": "",
    "CORE_AUTOMATION_SUPABASE_API_KEY": "",
    "ADK_MEMORY_SERVICE_ENABLED": "false",
    "CORE_BRAIN_CHANNELS": "[]",
}


def load_model_env(env_file: str | None) -> None:
    """Copy model-access variables from *env_file* into ``os.environ``."""
    if env_file and Path(env_file).is_file():
        from dotenv import dotenv_values

        source = dotenv_values(env_file)
        for key in _MODEL_ENV_KEYS:
            value = source.get(key)
            if value and key not in os.environ:
                os.environ[key] = value
    os.environ.update(_EVAL_ENV_OVERRIDES)


def endpoint_configured() -> bool:
    """Return True when both a proxy base URL and an API key are present."""
    base = os.getenv("OPENAI_BASE_URL") or os.getenv("LITELLM_BASE_URL")
    key = os.getenv("OPENAI_API_KEY") or os.getenv("LITELLM_API_KEY")
    return bool(base and base.strip() and key and key.strip())


def skip_or_fail(name: str, *, require: bool) -> None:
    """Exit 0 with a SKIP line, or exit 2 when ``--require-endpoint`` is set."""
    message = (
        f"SKIP {name}: no model endpoint configured. Set OPENAI_BASE_URL and "
        "OPENAI_API_KEY (or LITELLM_BASE_URL / LITELLM_API_KEY), or pass "
        "--env-file pointing at a file that sets them."
    )
    print(message, flush=True)
    raise SystemExit(2 if require else 0)


def ensure_repo_on_path() -> None:
    """Make the repository root importable when a runner is run as a script."""
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))


def write_results(prefix: str, payload: dict[str, Any], out: str | None) -> Path:
    """Write *payload* as JSON and return the path written."""
    if out:
        path = Path(out)
    else:
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        path = RESULTS_DIR / f"{prefix}-{stamp}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n")
    return path


def pct(numerator: int, denominator: int) -> str:
    """Format a ratio as ``n/d (xx.x%)``."""
    if not denominator:
        return f"{numerator}/0 (n/a)"
    return f"{numerator}/{denominator} ({100 * numerator / denominator:.1f}%)"


# ---------------------------------------------------------------------------
# Latency, tokens and cost
# ---------------------------------------------------------------------------
#
# Every model call in a case is recorded as ``{"model", "input_tokens",
# "cached_input_tokens", "cache_write_tokens", "output_tokens"}`` (the same
# breakdown the cost ledger uses). Cost is priced afterwards from, in order:
#   1. a ``--rates`` JSON file: {model: {"input", "cached_input", "cache_write",
#      "output"}} in USD per million tokens (same shape as ``llm_model_rates``);
#   2. LiteLLM's bundled price map, when it knows the model name.
# If any call in a case uses a model neither source can price, that case's
# cost is ``None``. Costs are never guessed.

TOKEN_FIELDS = (
    "input_tokens",
    "cached_input_tokens",
    "cache_write_tokens",
    "output_tokens",
)


def usage_from_response(callback_context: Any, llm_response: Any) -> dict[str, Any]:
    """Return one call record from an ADK ``LlmResponse``."""
    from src.cost.attribution import extract_model_name, extract_token_counts

    record: dict[str, Any] = dict(
        extract_token_counts(getattr(llm_response, "usage_metadata", None))
    )
    record["model"] = extract_model_name(callback_context, llm_response)
    return record


def load_rates(path: str | None) -> dict[str, dict[str, float]]:
    """Load a ``--rates`` file (USD per million tokens), or return {}."""
    if not path:
        return {}
    raw = json.loads(Path(path).read_text())
    if not isinstance(raw, dict):
        raise ValueError("rates file must be a JSON object keyed by model name")
    return {str(k): {f: float(v) for f, v in dict(r).items()} for k, r in raw.items()}


def _litellm_rate(model: str) -> dict[str, float] | None:
    """Per-million-token rates from LiteLLM's price map, if it knows *model*."""
    try:
        import litellm
    except Exception:  # noqa: BLE001 - optional dependency path
        return None
    from src.cost.attribution import normalize_model_name

    for name in (model, normalize_model_name(model)):
        entry = litellm.model_cost.get(name)
        if not entry or entry.get("input_cost_per_token") is None:
            continue
        per_tok_in = float(entry.get("input_cost_per_token") or 0.0)
        per_tok_out = float(entry.get("output_cost_per_token") or 0.0)
        cached = entry.get("cache_read_input_token_cost")
        write = entry.get("cache_creation_input_token_cost")
        return {
            "input": per_tok_in * 1e6,
            "cached_input": float(cached if cached is not None else per_tok_in) * 1e6,
            "cache_write": float(write if write is not None else per_tok_in) * 1e6,
            "output": per_tok_out * 1e6,
        }
    return None


def price_calls(
    calls: list[dict[str, Any]], rates: dict[str, dict[str, float]]
) -> tuple[float | None, str]:
    """Price a case's model calls. Returns ``(usd or None, source)``."""
    if not calls:
        return None, "unavailable"
    total = 0.0
    sources: set[str] = set()
    for call in calls:
        model = str(call.get("model") or "unknown")
        rate = rates.get(model)
        source = "rates_file"
        if rate is None:
            from src.cost.attribution import normalize_model_name

            rate = rates.get(normalize_model_name(model))
        if rate is None:
            rate = _litellm_rate(model)
            source = "litellm_cost_map"
        if rate is None:
            return None, "unavailable"
        sources.add(source)
        total += (
            call.get("input_tokens", 0) * rate.get("input", 0.0)
            + call.get("cached_input_tokens", 0)
            * rate.get("cached_input", rate.get("input", 0.0))
            + call.get("cache_write_tokens", 0)
            * rate.get("cache_write", rate.get("input", 0.0))
            + call.get("output_tokens", 0) * rate.get("output", 0.0)
        ) / 1e6
    return round(total, 6), "+".join(sorted(sources))


def usage_fields(
    calls: list[dict[str, Any]], rates: dict[str, dict[str, float]]
) -> dict[str, Any]:
    """Per-case usage block: call count, token totals, models, cost."""
    tokens = {f: sum(int(c.get(f, 0)) for c in calls) for f in TOKEN_FIELDS}
    cost, source = price_calls(calls, rates)
    return {
        "model_calls": len(calls),
        "models": sorted({str(c.get("model") or "unknown") for c in calls}),
        "tokens": {**tokens, "total": sum(tokens.values())},
        "cost_usd": cost,
        "cost_source": source,
    }


def _percentile(values: list[float], q: float) -> float | None:
    """Nearest-rank percentile (q in 0..100)."""
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, math.ceil(len(ordered) * q / 100))
    return ordered[rank - 1]


def _median(values: list[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) / 2


def latency_cost_summary(items: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate ``seconds`` and ``usage`` over successful cases."""
    ok = [i for i in items if not i.get("error")]
    secs = [float(i["seconds"]) for i in ok if i.get("seconds") is not None]
    totals = [float(i["usage"]["tokens"]["total"]) for i in ok if i.get("usage")]
    costs = [
        float(i["usage"]["cost_usd"])
        for i in ok
        if i.get("usage") and i["usage"].get("cost_usd") is not None
    ]
    sources = sorted(
        {i["usage"]["cost_source"] for i in ok if i.get("usage")} or {"unavailable"}
    )

    def r(value: float | None, nd: int = 1) -> float | None:
        return None if value is None else round(value, nd)

    return {
        "cases": len(ok),
        "latency_s": {
            "median": r(_median(secs)),
            "p90": r(_percentile(secs, 90)),
            "mean": r(sum(secs) / len(secs) if secs else None),
        },
        "tokens_per_case": {
            "median": r(_median(totals), 0),
            "mean": r(sum(totals) / len(totals) if totals else None, 0),
        },
        "cost_usd": {
            "priced_cases": len(costs),
            "median": r(_median(costs), 4),
            "mean": r(sum(costs) / len(costs) if costs else None, 4),
            "total": r(sum(costs) if costs else None, 4),
        },
        "cost_source": sources,
    }


def format_latency_cost(label: str, s: dict[str, Any]) -> str:
    """Render a latency/cost summary as plain text."""
    lat, tok, cost = s["latency_s"], s["tokens_per_case"], s["cost_usd"]

    def money(v: float | None) -> str:
        return "n/a" if v is None else f"${v:.4f}"

    return "\n".join(
        [
            f"{label} latency and cost ({s['cases']} successful cases)",
            f"  latency (s)     : median {lat['median']}, p90 {lat['p90']}, mean {lat['mean']}",
            f"  tokens per case : median {tok['median']}, mean {tok['mean']}",
            f"  cost per case   : median {money(cost['median'])}, mean {money(cost['mean'])}"
            f" ({cost['priced_cases']}/{s['cases']} priced; source {', '.join(s['cost_source'])})",
            f"  cost for run    : {money(cost['total'])}",
        ]
    )
