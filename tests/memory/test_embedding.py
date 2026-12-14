"""Unit tests for ADK memory embedding helpers."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.memory.embedding import embed_texts


@pytest.mark.asyncio
async def test_embed_texts_passes_timeout_to_litellm() -> None:
    fake_response = MagicMock()
    fake_response.data = [MagicMock(index=0, embedding=[0.1, 0.2, 0.3])]

    with (
        patch("src.memory.embedding.settings.ADK_MEMORY_EMBEDDING_TIMEOUT", 42.5),
        patch(
            "src.memory.embedding.tracked_aembedding", new_callable=AsyncMock
        ) as mock_aembedding,
    ):
        mock_aembedding.return_value = fake_response
        vectors = await embed_texts(["hello"])

    assert vectors == [[0.1, 0.2, 0.3]]
    mock_aembedding.assert_called_once()
    assert mock_aembedding.call_args.kwargs["timeout"] == 42.5
