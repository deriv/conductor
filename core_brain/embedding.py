"""OpenAIEmbeddings-backed embedding for Core Brain (configurable model and dimensions)."""

from __future__ import annotations

import threading
from typing import Any

from langchain_openai import OpenAIEmbeddings

from src.config.settings import settings
from src.logging import get_logger

logger = get_logger(__name__)

_lock = threading.Lock()
_embedder: OpenAIEmbeddings | None = None


def _get_embedder() -> OpenAIEmbeddings:
    global _embedder  # noqa: PLW0603
    if _embedder is None:
        with _lock:
            if _embedder is None:
                _embedder = OpenAIEmbeddings(
                    model=settings.CORE_BRAIN_EMBEDDING_MODEL,
                    openai_api_base=settings.OPENAI_BASE_URL,
                    openai_api_key=settings.OPENAI_API_KEY,
                    dimensions=settings.CORE_BRAIN_EMBEDDING_DIMS,
                    default_headers=settings.litellm_cloudflare_headers or None,
                )
    return _embedder


def embed_texts(texts: list[str]) -> list[list[float]]:
    """Return embeddings for a batch of texts using the configured model.

    Args:
        texts: Non-empty list of strings to embed. Empty strings are embedded as-is;
               callers should filter out blank messages before calling.

    Returns:
        List of float vectors, one per input text (length == ``len(texts)``).

    Raises:
        ValueError: If ``texts`` is empty.
        Exception: Propagates any API error to the caller for retry handling.

    """
    if not texts:
        raise ValueError("embed_texts called with an empty list")
    return _get_embedder().embed_documents(texts)


def embedding_dimensions() -> int:
    """Return the configured output dimension for the Core Brain embedding model."""
    return settings.CORE_BRAIN_EMBEDDING_DIMS


def embedding_model_name() -> str:
    """Return the model identifier used for Core Brain embeddings."""
    return settings.CORE_BRAIN_EMBEDDING_MODEL


def cast_to_pgvector(vec: list[float]) -> Any:  # noqa: ANN401
    """Format a float vector as a Postgres-compatible string for Supabase REST upserts."""
    return "[" + ",".join(str(v) for v in vec) + "]"
