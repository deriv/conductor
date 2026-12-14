"""Supabase LLM usage ledger writer (billing/attribution only).

Fails open: never raises into agent turns. No prompts/outputs are stored.
"""

from __future__ import annotations

import asyncio
import hashlib
import threading
import uuid
from datetime import UTC, datetime
from typing import Any

from src.config.settings import settings
from src.cost.attribution import canonical_repository_slug
from src.logging import get_logger

logger = get_logger(__name__)

_CLIENT_LOCK = threading.Lock()
_CLIENT: Any | None = None
_ORIGIN_MAX = 64
_EXTERNAL_ID_MAX = 200
_MODEL_MAX = 200
_TEXT_MAX = 300


def _clamp_nonneg_int(value: object) -> int:
    try:
        n = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0
    return max(0, n)


def _optional_cost(value: object) -> float | None:
    if value is None:
        return None
    try:
        n = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    if not (n >= 0) or n != n:  # NaN check
        return None
    return round(n, 8)


def _safe_text(value: object | None, *, max_len: int) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    return text[:max_len]


def _get_client() -> Any | None:
    """Lazy singleton Supabase client for ledger writes."""
    global _CLIENT
    if _CLIENT is not None:
        return _CLIENT
    with _CLIENT_LOCK:
        if _CLIENT is not None:
            return _CLIENT
        url = (settings.CORE_AUTOMATION_SUPABASE_URL or "").strip()
        key = (settings.CORE_AUTOMATION_SUPABASE_API_KEY or "").strip()
        if not url or not key:
            logger.warning("llm_usage_ledger_missing_supabase_credentials")
            return None
        try:
            from src.supabase.client import create_patched_client

            _CLIENT = create_patched_client(url, key)
        except Exception as exc:  # noqa: BLE001 — fail open
            logger.warning("llm_usage_ledger_client_init_failed", error=str(exc))
            return None
        return _CLIENT


def make_external_id(*parts: object) -> str:
    """Stable external id; hashes when the joined key is too long."""
    raw = "|".join(str(p).strip() for p in parts if p is not None and str(p).strip())
    if not raw:
        raw = uuid.uuid4().hex
    if len(raw) <= _EXTERNAL_ID_MAX:
        return raw
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    return f"h:{digest}"


def record_llm_usage_event(
    *,
    origin: str,
    external_id: str,
    model: str,
    input_tokens: int = 0,
    cached_input_tokens: int = 0,
    cache_write_tokens: int = 0,
    output_tokens: int = 0,
    cost_usd: float | None = None,
    occurred_at: datetime | str | None = None,
    app_name: str | None = None,
    session_id: str | None = None,
    user_email: str | None = None,
    person: str | None = None,
    cost_source: str | None = None,
    workflow: str | None = None,
    job_id: str | None = None,
    entrypoint: str | None = None,
    repository: str | None = None,
    domain: str | None = None,
) -> bool:
    """Insert one ledger row. Returns True on success/duplicate, False on skip/error."""
    if not settings.LLM_COST_TRACKING_ENABLED:
        return False

    origin_s = _safe_text(origin, max_len=_ORIGIN_MAX)
    external_s = _safe_text(external_id, max_len=_EXTERNAL_ID_MAX)
    model_s = _safe_text(model, max_len=_MODEL_MAX) or "unknown"
    if not origin_s or not external_s:
        return False

    in_tok = _clamp_nonneg_int(input_tokens)
    cache_read = _clamp_nonneg_int(cached_input_tokens)
    cache_write = _clamp_nonneg_int(cache_write_tokens)
    out_tok = _clamp_nonneg_int(output_tokens)
    if in_tok + cache_read + cache_write + out_tok <= 0 and cost_usd is None:
        return False

    if isinstance(occurred_at, datetime):
        occurred_iso = occurred_at.astimezone(UTC).isoformat()
    elif isinstance(occurred_at, str) and occurred_at.strip():
        occurred_iso = occurred_at.strip()
    else:
        occurred_iso = datetime.now(UTC).isoformat()

    row = {
        "occurred_at": occurred_iso,
        "origin": origin_s,
        "external_id": external_s,
        "model": model_s,
        "input_tokens": in_tok,
        "cached_input_tokens": cache_read,
        "cache_write_tokens": cache_write,
        "output_tokens": out_tok,
        "cost_usd": _optional_cost(cost_usd),
        "app_name": _safe_text(app_name, max_len=_TEXT_MAX),
        "session_id": _safe_text(session_id, max_len=_TEXT_MAX),
        "user_email": _safe_text(user_email, max_len=_TEXT_MAX),
        "person": _safe_text(person, max_len=_TEXT_MAX),
        "cost_source": _safe_text(cost_source, max_len=_TEXT_MAX),
        "workflow": _safe_text(workflow, max_len=_TEXT_MAX),
        "job_id": _safe_text(job_id, max_len=_TEXT_MAX),
        "entrypoint": _safe_text(entrypoint, max_len=_TEXT_MAX),
        "repository": _safe_text(
            canonical_repository_slug(repository), max_len=_TEXT_MAX
        ),
        "domain": _safe_text(domain.lower() if domain else None, max_len=_TEXT_MAX),
    }

    client = _get_client()
    if client is None:
        return False
    try:
        client.table("llm_usage_events").upsert(
            row,
            on_conflict="origin,external_id",
        ).execute()
        return True
    except Exception as exc:  # noqa: BLE001 — fail open
        logger.warning(
            "llm_usage_ledger_write_failed",
            origin=origin_s,
            model=model_s,
            error=str(exc),
        )
        return False


async def record_llm_usage_event_async(
    *,
    origin: str,
    external_id: str,
    model: str,
    **kwargs: Any,
) -> bool:
    """Same as ``record_llm_usage_event``; offloads the Supabase upsert off the loop.

    Callers on uvicorn's event loop must ``await`` this so the row is written
    before the turn continues. Do not ``create_task`` it — that drops billing.
    """
    return await asyncio.to_thread(
        record_llm_usage_event,
        origin=origin,
        external_id=external_id,
        model=model,
        **kwargs,
    )


def tokens_from_openai_usage(usage: object | None) -> dict[str, int]:
    """Map OpenAI/LiteLLM usage objects into ledger token columns."""
    if usage is None:
        return {
            "input_tokens": 0,
            "cached_input_tokens": 0,
            "cache_write_tokens": 0,
            "output_tokens": 0,
        }

    def _get(*names: str) -> int:
        for name in names:
            if isinstance(usage, dict):
                raw = usage.get(name)
            else:
                raw = getattr(usage, name, None)
            if raw is not None:
                return _clamp_nonneg_int(raw)
        return 0

    prompt = _get("prompt_tokens", "input_tokens", "prompt_token_count")
    completion = _get("completion_tokens", "output_tokens", "candidates_token_count")
    cache_read = _get(
        "cache_read_input_tokens",
        "prompt_cache_hit_tokens",
        "cached_content_token_count",
    )
    cache_write = _get(
        "cache_creation_input_tokens",
        "prompt_cache_creation_tokens",
        "cache_creation_input_token_count",
    )
    details = None
    if isinstance(usage, dict):
        details = usage.get("prompt_tokens_details")
    else:
        details = getattr(usage, "prompt_tokens_details", None)
    if details is not None:
        if cache_read <= 0:
            cache_read = _clamp_nonneg_int(
                details.get("cached_tokens")
                if isinstance(details, dict)
                else getattr(details, "cached_tokens", 0)
            )
        if cache_write <= 0:
            cache_write = _clamp_nonneg_int(
                details.get("cache_creation_tokens")
                if isinstance(details, dict)
                else getattr(details, "cache_creation_tokens", 0)
            )

    cache_read = min(cache_read, prompt) if prompt else cache_read
    uncached = max(0, prompt - cache_read - cache_write)
    return {
        "input_tokens": uncached,
        "cached_input_tokens": cache_read,
        "cache_write_tokens": cache_write,
        "output_tokens": completion,
    }


def cost_from_litellm_response(response: object | None) -> float | None:
    """Best-effort provider cost from a LiteLLM response object."""
    if response is None:
        return None
    for attr in ("_hidden_params", "hidden_params"):
        hidden = getattr(response, attr, None)
        if isinstance(hidden, dict):
            cost = _optional_cost(hidden.get("response_cost"))
            if cost is not None:
                return cost
    return _optional_cost(getattr(response, "response_cost", None))
