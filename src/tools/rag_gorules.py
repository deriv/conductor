"""RAG tools for GoRules documentation."""

from langchain_core.vectorstores import VectorStoreRetriever

from src.config.settings import settings
from src.logging import get_logger
from src.tools.rag_common import (
    create_documentation_search_tool,
    initialize_retriever_from_markdown_folders,
)
from src.tools.rag_common import (
    expand_query as shared_expand_query,
)
from src.utils.markdown import get_all_markdown_files, load_markdown_files
from src.utils.spotlight import wrap_untrusted

logger = get_logger(__name__)

_retriever: VectorStoreRetriever | None = None
_is_initialized = False


def _initialize_rag_system() -> VectorStoreRetriever:
    """Initialize the GoRules RAG retriever lazily."""
    global _retriever, _is_initialized  # noqa: PLW0603

    if _is_initialized and _retriever is not None:
        logger.info("rag_system_already_initialized_using_cached_instance")
        return _retriever

    retriever = initialize_retriever_from_markdown_folders(
        [
            ("GoRules documentation", settings.GORULES_DOCS_FOLDER),
            ("GoRules best practices", settings.GORULES_BEST_PRACTICES_FOLDER),
        ],
        get_all_markdown_files_fn=get_all_markdown_files,
        load_markdown_files_fn=load_markdown_files,
        embedding_model="text-embedding-3-large",
        score_threshold=settings.RAG_SCORE_THRESHOLD,
        top_k=settings.RAG_TOP_K,
        logger=logger,
        embeddings_error_label="LiteLLMEmbeddings",
        embeddings_error_hint=(
            "Please ensure litellm is configured and you are authenticated with GCP "
            "(e.g., `gcloud auth application-default login`)"
        ),
    )

    _retriever = retriever
    _is_initialized = True
    return retriever


def _get_retriever() -> VectorStoreRetriever:
    """Get the cached GoRules retriever, initializing it if needed."""
    if not _is_initialized:
        return _initialize_rag_system()
    if _retriever is None:
        return _initialize_rag_system()
    return _retriever


def _expand_query(original_query: str) -> list[str]:
    """Expand a GoRules query into alternative documentation searches."""
    expansion_prompt = f"""Given the following user query about GoRules (a business rules engine and decision table system), generate 4-5 alternative search queries that would help retrieve relevant documentation. The queries should:

1. Rephrase the original query using different terms and synonyms
2. Break down complex queries into specific aspects
3. Include relevant technical terms and GoRules-specific concepts (decision tables, expressions, rules, etc.)
4. Cover both implementation details and best practices
5. Use simpler and more general terms that might appear in documentation

Original query:
{wrap_untrusted(original_query, source="user_query")}

Respond with ONLY the alternative queries, one per line, without numbering or explanation."""

    return shared_expand_query(
        original_query,
        expansion_prompt=expansion_prompt,
        model=settings.RAG_QUERY_EXPANSION_MODEL,
        temperature=settings.RAG_QUERY_EXPANSION_TEMPERATURE,
        logger=logger,
    )


SEARCH_GORULES_DOCUMENTATION_DOCSTRING = """Search the GoRules documentation and best practices.

    This is the PRIMARY tool for acquiring knowledge about GoRules. You must use this
    tool before making assumptions about syntax, features, or configuration.

    Use this tool for:
    1. Initial Research: Understanding features, node types (Decision Tables, Functions), and hit policies.
    2. Syntax Verification: Checking JSON Schema validation, expression language details (ZEN), and API formats.
    3. Error Resolution: Debugging validation errors or unexpected behaviors during implementation.
    4. Best Practices: Naming conventions, performance optimization, and testing patterns.

    The tool accepts natural language queries (e.g., "how to use collect hit policy",
    "syntax for array mapping"). It retrieves information from both official documentation
    and internal best practice guides.

    Args:
        query: Natural language search query string.

    Returns:
        Formatted documentation results or error message.

    """


search_gorules_documentation = create_documentation_search_tool(
    tool_name="search_gorules_documentation",
    tool_docstring=SEARCH_GORULES_DOCUMENTATION_DOCSTRING,
    get_retriever_fn=_get_retriever,
    expand_query_fn=_expand_query,
    top_k=settings.RAG_TOP_K,
    logger=logger,
)
