"""LiteLLM-backed embeddings for ADK long-term memory."""

from __future__ import annotations

from typing import Any

from src.config.settings import settings
from src.llm.tracked_completion import tracked_aembedding
from src.logging import get_logger

logger = get_logger(__name__)


def _embedding_kwargs() -> dict[str, Any]:
    """Shared LiteLLM embedding options (text-embedding-3-large via proxy)."""
    kwargs: dict[str, Any] = {
        "model": settings.ADK_MEMORY_EMBEDDING_MODEL,
        "api_base": settings.OPENAI_BASE_URL,
        "api_key": settings.OPENAI_API_KEY,
        "dimensions": settings.ADK_MEMORY_EMBEDDING_DIMS,
        "timeout": settings.ADK_MEMORY_EMBEDDING_TIMEOUT,
    }
    cf_headers = settings.litellm_cloudflare_headers
    if cf_headers:
        kwargs["extra_headers"] = cf_headers
    return kwargs


def _vectors_from_response(response: Any) -> list[list[float]]:
    data = response.data if hasattr(response, "data") else response["data"]
    ordered = sorted(
        data,
        key=lambda item: item.index if hasattr(item, "index") else item["index"],
    )
    vectors: list[list[float]] = []
    for item in ordered:
        vec = item.embedding if hasattr(item, "embedding") else item["embedding"]
        vectors.append(list(vec))
    return vectors


async def embed_texts(texts: list[str]) -> list[list[float]]:
    """Return embeddings for a batch of texts using LiteLLM."""
    if not texts:
        raise ValueError("embed_texts called with an empty list")
    response = await tracked_aembedding(
        origin="embedding",
        cost_source="other",
        entrypoint="memory_embedding",
        app_name="memory",
        input=texts,
        **_embedding_kwargs(),
    )
    return _vectors_from_response(response)


async def embed_query(text: str) -> list[float]:
    """Embed a single search query using the ADK memory embedding model."""
    return (await embed_texts([text.strip()]))[0]


def cast_to_pgvector(vec: list[float]) -> Any:  # noqa: ANN401
    """Format a float vector as a Postgres-compatible string for Supabase REST upserts."""
    return "[" + ",".join(str(v) for v in vec) + "]"
