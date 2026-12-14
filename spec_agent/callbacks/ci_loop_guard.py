"""Preserve unattended Planner evidence without duplicate read payloads."""

from __future__ import annotations

from google.adk.agents.callback_context import CallbackContext
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse

from src.callbacks.context_evidence import deduplicate_file_reads
from src.logging import get_logger

logger = get_logger(__name__)


def compact_unattended_planner_context(
    callback_context: CallbackContext,
    llm_request: LlmRequest,
) -> LlmResponse | None:
    """Deduplicate exact reads; never truncate unique code or acceptance criteria."""
    removed = deduplicate_file_reads(llm_request)
    logger.info(
        "planner_context_deduplicated",
        removed_chars=removed,
        agent_name=callback_context.agent_name,
    )
    return None
