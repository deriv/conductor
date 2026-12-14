"""Shared helpers for agent documentation retrieval tools."""

from collections.abc import Callable, Sequence
from typing import Any

from langchain_community.embeddings import OpenAIEmbeddings
from langchain_community.vectorstores import FAISS
from langchain_core.documents import Document
from langchain_core.vectorstores import VectorStoreRetriever

from src.config.settings import settings
from src.llm.tracked_completion import tracked_completion


def initialize_retriever_from_markdown_folders(
    folder_specs: Sequence[tuple[str, str]],
    *,
    get_all_markdown_files_fn: Callable[[str], list[str]],
    load_markdown_files_fn: Callable[[list[str]], list[Document]],
    embedding_model: str,
    score_threshold: float,
    top_k: int,
    logger: Any,  # noqa: ANN401
    embeddings_error_label: str = "OpenAIEmbeddings",
    embeddings_error_hint: str = "Please ensure OpenAI API is configured correctly",
) -> VectorStoreRetriever:
    """Build a FAISS retriever from one or more markdown folders."""
    logger.info("initializing_rag_system_for_the_first_time")

    all_documents: list[Document] = []
    loaded_counts: list[str] = []

    for label, folder_path in folder_specs:
        logger.info("searching_for_in", label=label, folder_path=folder_path)
        doc_paths = get_all_markdown_files_fn(folder_path)
        docs = load_markdown_files_fn(doc_paths)
        all_documents.extend(docs)
        loaded_counts.append(f"{len(docs)} {label}")

    logger.info(
        "Loaded {} ({} total) for RAG indexing.".format(
            ", ".join(loaded_counts), len(all_documents)
        )
    )
    if not all_documents:
        folders = ", ".join(folder for _, folder in folder_specs)
        msg = (
            "No markdown documentation found for RAG indexing "
            f"(searched: {folders}). Populate at least one folder."
        )
        logger.warning("rag_no_documents_found", folders=folders)
        raise ValueError(msg)

    logger.info("preparing_to_index_full_documents_no_chunking", len=len(all_documents))

    try:
        embeddings = OpenAIEmbeddings(model=embedding_model)
    except Exception as e:
        logger.error(
            "failed_to_initialize",
            embeddings_error_label=embeddings_error_label,
            error=e,
        )
        logger.error("embeddings_error", message=embeddings_error_hint)
        raise

    logger.info("creating_faiss_vector_store_from_full_documents")
    vector_store = FAISS.from_documents(all_documents, embeddings)
    retriever = vector_store.as_retriever(
        search_type="similarity_score_threshold",
        search_kwargs={
            "score_threshold": score_threshold,
            "k": top_k,
        },
    )
    logger.info("vector_store_and_retriever_created_successfully")
    return retriever


def expand_query(
    original_query: str,
    *,
    expansion_prompt: str,
    model: str,
    temperature: float,
    logger: Any,  # noqa: ANN401
) -> list[str]:
    """Expand a query using an LLM, falling back to the original on failure."""
    logger.info("expanding_query", original_query=original_query)

    try:
        kwargs: dict[str, Any] = {
            "model": model,
            "messages": [{"role": "user", "content": expansion_prompt}],
            "temperature": temperature,
        }
        cf_headers = settings.litellm_cloudflare_headers
        if cf_headers:
            kwargs["extra_headers"] = cf_headers
        response = tracked_completion(
            origin="rag",
            cost_source="other",
            entrypoint="rag_expand_query",
            app_name="rag",
            person="Unattributed",
            **kwargs,
        )
        expanded_text = response.choices[0].message.content  # type: ignore
        if expanded_text is None:
            logger.warning("query_expansion_returned_none_using_original_query_only")
            return [original_query]

        expanded_queries = [
            q.strip() for q in expanded_text.strip().split("\n") if q.strip()
        ]
        logger.info("generated_additional_queries", len=len(expanded_queries))
        return [original_query] + expanded_queries
    except Exception as e:
        logger.warning("query_expansion_failed_using_original_query_only", error=e)
        return [original_query]


def search_documents(
    query: str,
    *,
    retriever: VectorStoreRetriever,
    expand_query_fn: Callable[[str], list[str]],
    top_k: int,
    logger: Any,  # noqa: ANN401
    search_log_prefix: str = "Agentic RAG",
    empty_message: str = "No relevant documentation found for that query.",
    error_message: str = "Error: Could not retrieve documentation.",
    success_message_template: str = (
        "{prefix}: Found and using {doc_count} relevant document(s) "
        "from {query_count} expanded queries."
    ),
) -> str:
    """Retrieve, dedupe, and format documentation search results."""
    logger.info("searching_for_query", search_log_prefix=search_log_prefix, query=query)

    try:
        expanded_queries = expand_query_fn(query)
        all_docs: list[Document] = []
        seen_sources: set[str] = set()

        for expanded_query in expanded_queries:
            results = retriever.invoke(expanded_query)
            for doc in results:
                source = str(doc.metadata.get("source", "N/A"))
                if source not in seen_sources:
                    all_docs.append(doc)
                    seen_sources.add(source)

        results = all_docs[:top_k]
        formatted_results = "\n\n---\n\n".join(
            [
                f"Source: {doc.metadata.get('source', 'N/A')}\n\n{doc.page_content}"
                for doc in results
            ]
        )
        if not formatted_results:
            return empty_message

        logger.info(
            success_message_template.format(
                prefix=search_log_prefix,
                doc_count=len(results),
                query_count=len(expanded_queries),
            )
        )
        return formatted_results
    except Exception as e:
        logger.error("error_during_rag_retrieval", error=e)
        return error_message


def create_documentation_search_tool(
    *,
    tool_name: str,
    tool_docstring: str,
    get_retriever_fn: Callable[[], VectorStoreRetriever],
    expand_query_fn: Callable[[str], list[str]],
    top_k: int,
    logger: Any,  # noqa: ANN401
    search_log_prefix: str = "Agentic RAG",
    empty_message: str = "No relevant documentation found for that query.",
    error_message: str = "Error: Could not retrieve documentation.",
    success_message_template: str = (
        "{prefix}: Found and using {doc_count} relevant document(s) "
        "from {query_count} expanded queries."
    ),
) -> Callable[[str], str]:
    """Create a public documentation search tool with a stable name/docstring."""

    def search_tool(query: str) -> str:
        try:
            retriever = get_retriever_fn()
        except Exception as e:
            logger.error("rag_retriever_unavailable", error=e)
            return error_message
        return search_documents(
            query,
            retriever=retriever,
            expand_query_fn=expand_query_fn,
            top_k=top_k,
            logger=logger,
            search_log_prefix=search_log_prefix,
            empty_message=empty_message,
            error_message=error_message,
            success_message_template=success_message_template,
        )

    search_tool.__name__ = tool_name
    search_tool.__doc__ = tool_docstring
    return search_tool
