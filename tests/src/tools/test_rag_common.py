"""Tests for shared RAG helper functions."""

import sys
from pathlib import Path
from unittest.mock import MagicMock

from langchain_core.documents import Document

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from src.tools import rag_common  # noqa: E402


def test_expand_query_returns_original_and_expansions(mocker) -> None:
    """Expanded queries should include the original query first."""
    mock_response = MagicMock()
    mock_response.choices = [MagicMock(message=MagicMock(content="alt one\nalt two"))]
    mocker.patch("src.tools.rag_common.tracked_completion", return_value=mock_response)

    results = rag_common.expand_query(
        "original",
        expansion_prompt="prompt",
        model="model",
        temperature=0.0,
        logger=MagicMock(),
    )

    assert results == ["original", "alt one", "alt two"]  # nosec


def test_search_documents_dedupes_sources() -> None:
    """Search results should dedupe repeated sources across expansions."""
    retriever = MagicMock()
    retriever.invoke.side_effect = [
        [
            Document(page_content="one", metadata={"source": "a.md"}),
            Document(page_content="two", metadata={"source": "b.md"}),
        ],
        [Document(page_content="dup", metadata={"source": "a.md"})],
    ]

    result = rag_common.search_documents(
        "query",
        retriever=retriever,
        expand_query_fn=lambda query: ["query", "alt"],
        top_k=5,
        logger=MagicMock(),
    )

    assert "Source: a.md" in result  # nosec
    assert "Source: b.md" in result  # nosec
    assert result.count("Source: a.md") == 1  # nosec


def test_initialize_retriever_from_markdown_folders_builds_retriever(mocker) -> None:
    """Retriever initialization should load docs, build FAISS, and return retriever."""
    mock_embeddings = MagicMock()
    mock_vector_store = MagicMock()
    mock_retriever = MagicMock()
    mock_vector_store.as_retriever.return_value = mock_retriever
    mocker.patch("src.tools.rag_common.OpenAIEmbeddings", return_value=mock_embeddings)
    mocker.patch(
        "src.tools.rag_common.FAISS.from_documents",
        return_value=mock_vector_store,
    )

    docs = [Document(page_content="doc", metadata={"source": "a.md"})]
    retriever = rag_common.initialize_retriever_from_markdown_folders(
        [("Docs", "/tmp/docs"), ("Best practices", "/tmp/best")],
        get_all_markdown_files_fn=lambda folder: [f"{folder}/a.md"],
        load_markdown_files_fn=lambda paths: docs,
        embedding_model="embed-model",
        score_threshold=0.5,
        top_k=3,
        logger=MagicMock(),
    )

    assert retriever is mock_retriever  # nosec
    rag_common.FAISS.from_documents.assert_called_once_with(
        docs + docs, mock_embeddings
    )


def test_create_documentation_search_tool_preserves_name_and_docstring() -> None:
    """Generated documentation tools should keep stable public metadata."""
    tool = rag_common.create_documentation_search_tool(
        tool_name="search_example_documentation",
        tool_docstring="Example docstring.",
        get_retriever_fn=lambda: MagicMock(),
        expand_query_fn=lambda query: [query],
        top_k=1,
        logger=MagicMock(),
    )

    assert tool.__name__ == "search_example_documentation"  # nosec
    assert tool.__doc__ == "Example docstring."  # nosec


def test_initialize_retriever_raises_clear_error_when_no_documents() -> None:
    """Empty/missing documentation folders should fail with a clear error."""
    import pytest

    with pytest.raises(ValueError, match="No markdown documentation found"):
        rag_common.initialize_retriever_from_markdown_folders(
            [("Docs", "/tmp/missing")],
            get_all_markdown_files_fn=lambda folder: [],
            load_markdown_files_fn=lambda paths: [],
            embedding_model="embed-model",
            score_threshold=0.5,
            top_k=3,
            logger=MagicMock(),
        )


def test_search_tool_returns_error_message_when_retriever_unavailable() -> None:
    """Search tool should degrade gracefully when the retriever cannot be built."""

    def _raise() -> None:
        raise ValueError("no docs")

    tool = rag_common.create_documentation_search_tool(
        tool_name="search_example_documentation",
        tool_docstring="Example docstring.",
        get_retriever_fn=_raise,
        expand_query_fn=lambda query: [query],
        top_k=1,
        logger=MagicMock(),
        error_message="docs unavailable",
    )

    assert tool("anything") == "docs unavailable"  # nosec
