"""Hybrid FTS + semantic search helpers (RRF in Postgres RPCs)."""

from __future__ import annotations

from typing import Any

from src.config.settings import settings


def memory_hybrid_rpc_params(
    query: str,
    query_embedding: list[float],
    *,
    app_name: str,
    user_email: str,
    match_count: int | None = None,
) -> dict[str, Any]:
    """Build args for ``hybrid_match_storage_memories``."""
    return {
        "query_text": query.strip(),
        "query_embedding": query_embedding,
        "match_count": match_count or max(1, int(settings.ADK_MEMORY_SEARCH_LIMIT)),
        "filter_app_name": app_name,
        "filter_user_email": user_email,
        "match_threshold": float(settings.ADK_MEMORY_SEMANTIC_THRESHOLD),
        "rrf_k": int(settings.HYBRID_SEARCH_RRF_K),
        "fts_weight": float(settings.HYBRID_SEARCH_FTS_WEIGHT),
        "semantic_weight": float(settings.HYBRID_SEARCH_SEMANTIC_WEIGHT),
    }


def memory_fts_rpc_params(
    query: str,
    *,
    app_name: str,
    user_email: str,
    match_count: int | None = None,
) -> dict[str, Any]:
    """Build args for ``fts_match_storage_memories``."""
    return {
        "query_text": query.strip(),
        "match_count": match_count or max(1, int(settings.ADK_MEMORY_SEARCH_LIMIT)),
        "filter_app_name": app_name,
        "filter_user_email": user_email,
    }


def core_brain_hybrid_rpc_params(
    query: str,
    query_embedding: list[float],
    *,
    match_count: int,
    filter_channel: str | None = None,
    filter_sender: str | None = None,
) -> dict[str, Any]:
    """Build args for ``hybrid_match_core_brain_messages``."""
    return {
        "query_text": query.strip(),
        "query_embedding": query_embedding,
        "match_count": match_count,
        "match_threshold": float(settings.CORE_BRAIN_SEMANTIC_THRESHOLD),
        "filter_channel": filter_channel,
        "filter_sender": filter_sender,
        "rrf_k": int(settings.HYBRID_SEARCH_RRF_K),
        "fts_weight": float(settings.HYBRID_SEARCH_FTS_WEIGHT),
        "semantic_weight": float(settings.HYBRID_SEARCH_SEMANTIC_WEIGHT),
    }


def core_brain_fts_rpc_params(
    query: str,
    *,
    match_count: int,
    filter_channel: str | None = None,
    filter_sender: str | None = None,
) -> dict[str, Any]:
    """Build args for ``fts_match_core_brain_messages``."""
    return {
        "query_text": query.strip(),
        "match_count": match_count,
        "filter_channel": filter_channel,
        "filter_sender": filter_sender,
    }
