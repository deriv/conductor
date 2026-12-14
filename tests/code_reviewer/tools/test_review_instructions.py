"""Tests for Code Reviewer repository instruction tools."""

import sys
from pathlib import Path
from unittest.mock import patch

from pytest import MonkeyPatch

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from code_reviewer.tools import review_instructions as target_module


def _with_allowed_path(repo_path: Path):
    """Patch allowed-path checks for review instruction tools."""
    return patch(
        "code_reviewer.tools.review_instructions._is_repo_path_allowed",
        return_value=True,
    )


def test_read_claude_review_instructions_rejects_empty_repo_path() -> None:
    result = target_module.read_claude_review_instructions("")

    assert result["found"] is False  # nosec
    assert result["error"] == "repo_path must not be empty."  # nosec


def test_read_claude_review_instructions_rejects_disallowed_path(
    tmp_path: Path,
) -> None:
    with patch(
        "code_reviewer.tools.review_instructions._is_repo_path_allowed",
        return_value=False,
    ):
        result = target_module.read_claude_review_instructions(str(tmp_path))

    assert result["found"] is False  # nosec
    assert "Access denied" in result["error"]  # nosec


def test_read_claude_review_instructions_returns_not_found_when_absent(
    tmp_path: Path,
) -> None:
    with _with_allowed_path(tmp_path):
        result = target_module.read_claude_review_instructions(str(tmp_path))

    assert result["found"] is False  # nosec
    assert result["error"] is None  # nosec
    assert result["path"] == str(tmp_path / "CLAUDE.md")  # nosec
    assert result["instructions"] == ""  # nosec


def test_read_claude_review_instructions_returns_root_file_content(
    tmp_path: Path,
) -> None:
    instructions = "Review public API changes carefully."
    (tmp_path / "CLAUDE.md").write_text(instructions)

    with _with_allowed_path(tmp_path):
        result = target_module.read_claude_review_instructions(str(tmp_path))

    assert result["found"] is True  # nosec
    assert result["path"] == str(tmp_path / "CLAUDE.md")  # nosec
    assert result["instructions"] == instructions  # nosec
    assert result["truncated"] is False  # nosec
    assert result["error"] is None  # nosec


def test_read_claude_review_instructions_truncates_large_file(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    monkeypatch.setattr(target_module, "_MAX_CLAUDE_MD_BYTES", 10)
    (tmp_path / "CLAUDE.md").write_text("0123456789EXTRA")

    with _with_allowed_path(tmp_path):
        result = target_module.read_claude_review_instructions(str(tmp_path))

    assert result["found"] is True  # nosec
    assert result["truncated"] is True  # nosec
    assert result["instructions"].startswith("0123456789")  # nosec
    assert "content truncated" in result["instructions"]  # nosec
