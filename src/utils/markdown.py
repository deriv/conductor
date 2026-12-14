"""Shared markdown loading helpers for agent documentation tooling."""

from pathlib import Path
from typing import Any

from langchain_core.documents import Document

from src.logging import get_logger

default_logger = get_logger(__name__)


def load_markdown_files(
    doc_paths: list[str],
    *,
    logger: Any = default_logger,  # noqa: ANN401
    log_label: str = "markdown documentation",
) -> list[Document]:
    """Load markdown files as LangChain documents."""
    logger.info("loading_files", len=len(doc_paths), log_label=log_label)
    documents: list[Document] = []

    for doc_path in doc_paths:
        path = Path(doc_path)
        if path.exists() and path.is_file():
            try:
                with open(path, encoding="utf-8") as f:
                    content = f.read()
                documents.append(
                    Document(page_content=content, metadata={"source": str(path)})
                )
                logger.debug("successfully_loaded_document", doc_path=doc_path)
            except Exception as e:
                logger.warning(
                    "could_not_read", doc_path=doc_path, error=e, exc_info=True
                )
        else:
            logger.warning("file_not_found", doc_path=doc_path)

    logger.info("successfully_loaded_documents", len=len(documents))
    return documents


def load_single_document(
    doc_path: str,
    *,
    logger: Any = default_logger,  # noqa: ANN401
    strip_content: bool = False,
) -> str:
    """Load one markdown file and return its content."""
    logger.info("loading_single_document", doc_path=doc_path)
    path = Path(doc_path)
    if not path.exists() or not path.is_file():
        logger.error("file_not_found", doc_path=doc_path)
        return ""

    try:
        content = path.read_text(encoding="utf-8")
        logger.debug("successfully_read_single_document", doc_path=doc_path)
        return content.strip() if strip_content else content
    except Exception as e:
        logger.error("could_not_read", doc_path=doc_path, error=e, exc_info=True)
        return ""


def get_all_markdown_files(
    folder_path: str,
    excluded_paths: str | None = None,
    *,
    logger: Any = default_logger,  # noqa: ANN401
) -> list[str]:
    """Get all markdown files from a directory tree."""
    logger.info("getting_all_markdown_files_from_folder", folder_path=folder_path)
    folder = Path(folder_path)
    if not folder.exists() or not folder.is_dir():
        logger.warning(
            "folder_not_found_or_is_not_a_directory", folder_path=folder_path
        )
        return []

    excluded_list = (
        [path.strip() for path in excluded_paths.split(",")] if excluded_paths else []
    )
    markdown_files = sorted(folder.rglob("*.md"))
    filtered_files = [f for f in markdown_files if str(f) not in excluded_list]

    logger.info(
        "found_markdown_files_in", len=len(filtered_files), folder_path=folder_path
    )
    return [str(f) for f in filtered_files]
