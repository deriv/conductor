"""Per-turn LLM token logging + ledger write.

Writes to ``llm_usage_events`` via the shared ADK helper (idempotent with
``LlmUsageLedgerPlugin``). Dollar estimates may also live in Langfuse.
"""

from __future__ import annotations

from src.config.settings import settings
from src.cost.attribution import extract_model_name, extract_token_counts
from src.logging import setup_logger

logger = setup_logger()


def compute_turn_cost(
    usage_metadata: object | None,
    *,
    model: str | None = None,
) -> tuple[float | None, dict[str, int | float | None]]:
    """Extract token breakdown. Cost USD is None until the ledger/provider supplies it."""
    tokens = extract_token_counts(usage_metadata)
    breakdown: dict[str, int | float | None] = {
        "input_tokens": tokens["input_tokens"],
        "cached_input_tokens": tokens["cached_input_tokens"],
        "cache_write_tokens": tokens["cache_write_tokens"],
        "output_tokens": tokens["output_tokens"],
        "cost_usd": None,
        "model": model or "unknown",
    }
    return None, breakdown


async def track_llm_turn_cost_after_model(
    callback_context: object,
    llm_response: object,
) -> None:
    """After-model callback: log tokens and upsert the usage ledger.

    Must be awaited (ADK and ``chain_after_model_callbacks`` already do) so the
    ledger write finishes before the response is returned.
    """
    if not settings.LLM_COST_TRACKING_ENABLED:
        return

    from google.adk.agents.callback_context import CallbackContext
    from google.adk.models.llm_response import LlmResponse

    if not isinstance(callback_context, CallbackContext) or not isinstance(
        llm_response, LlmResponse
    ):
        return

    agent_name = getattr(callback_context, "agent_name", None) or "unknown"
    usage = getattr(llm_response, "usage_metadata", None)
    model = extract_model_name(callback_context, llm_response)
    tokens = extract_token_counts(usage)

    logger.info(
        "[Cost][%s] cost=ledger model=%s (input=%s, cached=%s, cache_write=%s, output=%s)",
        agent_name,
        model,
        tokens["input_tokens"],
        tokens["cached_input_tokens"],
        tokens["cache_write_tokens"],
        tokens["output_tokens"],
    )

    try:
        from src.plugins.llm_usage_ledger import record_adk_turn_usage

        await record_adk_turn_usage(callback_context, llm_response)
    except Exception:  # noqa: BLE001 — fail open
        logger.warning("[Cost][%s] ledger write failed", agent_name, exc_info=True)
