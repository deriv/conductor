"""Tests for shared markdown utility helpers."""

import sys
from pathlib import Path
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from src.utils.markdown import (  # noqa: E402
    get_all_markdown_files,
    load_markdown_files,
    load_single_document,
)


def test_get_all_markdown_files_honors_exclusions(tmp_path: Path) -> None:
    """Excluded markdown paths should be filtered out."""
    included = tmp_path / "a.md"
    excluded = tmp_path / "b.md"
    included.write_text("# A")
    excluded.write_text("# B")

    results = get_all_markdown_files(
        str(tmp_path),
        excluded_paths=str(excluded),
        logger=MagicMock(),
    )

    assert results == [str(included)]  # nosec


def test_load_markdown_files_returns_documents(tmp_path: Path) -> None:
    """Loaded markdown files should retain content and source metadata."""
    file_path = tmp_path / "doc.md"
    file_path.write_text("# Title")

    documents = load_markdown_files([str(file_path)], logger=MagicMock())

    assert len(documents) == 1  # nosec
    assert documents[0].page_content == "# Title"  # nosec
    assert documents[0].metadata["source"] == str(file_path)  # nosec


def test_load_single_document_can_strip_content(tmp_path: Path) -> None:
    """Single-document loading should optionally strip whitespace."""
    file_path = tmp_path / "doc.md"
    file_path.write_text(" value \n")

    stripped = load_single_document(
        str(file_path),
        logger=MagicMock(),
        strip_content=True,
    )
    raw = load_single_document(str(file_path), logger=MagicMock())

    assert stripped == "value"  # nosec
    assert raw == " value \n"  # nosec
