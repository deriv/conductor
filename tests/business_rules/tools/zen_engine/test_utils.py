"""Tests for the Zen Engine utility functions."""

import os
import tempfile
from collections.abc import Generator
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from business_rules.tools.zen_engine import utils

# --- Mock Logger ---
mock_logger = MagicMock()


# --- Fixture: Patch the logger in utils ---
@pytest.fixture(autouse=True)
def patch_utils_logger() -> Generator[None]:
    """Patch the logger object in utils."""
    with patch.object(utils, "logger", mock_logger):
        mock_logger.reset_mock()
        yield
        mock_logger.reset_mock()


# --- Fixture: Temporary file system ---
@pytest.fixture
def temp_fs() -> Generator[str]:
    """Create a temporary file system structure."""
    with tempfile.TemporaryDirectory() as tmpdir:
        # Directories
        os.makedirs(os.path.join(tmpdir, "rules", "tier1"))
        os.makedirs(os.path.join(tmpdir, "rules", "tier2"))
        os.makedirs(os.path.join(tmpdir, "node_modules"))
        os.makedirs(os.path.join(tmpdir, ".git"))

        # Rule files
        open(os.path.join(tmpdir, "rules", "rule_a.json"), "w").close()
        open(os.path.join(tmpdir, "rules", "rule_b.yaml"), "w").close()
        open(os.path.join(tmpdir, "rules", "tier1", "rule_c.json"), "w").close()
        open(os.path.join(tmpdir, "rules", "tier2", "rule_d.txt"), "w").close()

        # Files excluded by default patterns
        open(os.path.join(tmpdir, "rules", "old_file~"), "w").close()
        open(os.path.join(tmpdir, "rules", ".hidden_file"), "w").close()
        open(os.path.join(tmpdir, "rules", "temp_file.tmp"), "w").close()
        open(os.path.join(tmpdir, "rules", "archive.zip"), "w").close()

        # Files in excluded directories
        open(os.path.join(tmpdir, "node_modules", "module.js"), "w").close()
        open(os.path.join(tmpdir, "other_file.json"), "w").close()

        yield tmpdir


# --- Tests for add_issue ---
def test_add_issue_error_with_context() -> None:
    """Test adding an error issue with context."""
    issues: list[dict[str, Any]] = []
    file_path = "path/to/file.json"
    message = "Invalid structure."
    context: utils.IssueContext = {"node_name": "DecisionNode", "field_name": "input"}

    utils.add_issue(issues, file_path, "error", message, context)

    expected_issue = {
        "level": "error",
        "file": file_path,
        "message": message,
        "node": "DecisionNode",
        "field": "input",
    }
    assert issues == [expected_issue]  # nosec

    expected_log = (
        "BP-ERROR [path/to/file.json] (Node: DecisionNode): Invalid structure."
    )
    mock_logger.error.assert_called_once_with("zen_engine_error", message=expected_log)
    mock_logger.warning.assert_not_called()
    mock_logger.info.assert_not_called()


def test_add_issue_warning_without_context() -> None:
    """Test adding a warning issue without context."""
    issues: list[dict[str, Any]] = []
    file_path = "path/to/file.yaml"
    message = "Deprecated feature used."

    utils.add_issue(issues, file_path, "warning", message)

    expected_issue = {
        "level": "warning",
        "file": file_path,
        "message": message,
    }
    assert issues == [expected_issue]  # nosec

    expected_log = "BP-WARNING [path/to/file.yaml]: Deprecated feature used."
    mock_logger.warning.assert_called_once_with(
        "zen_engine_warning", message=expected_log
    )
    mock_logger.error.assert_not_called()
    mock_logger.info.assert_not_called()


def test_add_issue_info_with_partial_context() -> None:
    """Test adding an info issue with partial context."""
    issues: list[dict[str, Any]] = []
    file_path = "path/to/info.dmn"
    message = "Optimization possible."
    context: utils.IssueContext = {"node_name": "Calculation"}

    utils.add_issue(issues, file_path, "info", message, context)

    expected_issue = {
        "level": "info",
        "file": file_path,
        "message": message,
        "node": "Calculation",
    }
    assert issues == [expected_issue]  # nosec

    expected_log = (
        "BP-INFO [path/to/info.dmn] (Node: Calculation): Optimization possible."
    )
    mock_logger.info.assert_called_once_with("zen_engine_info", message=expected_log)
    mock_logger.error.assert_not_called()
    mock_logger.warning.assert_not_called()


# --- Tests for find_files ---
def test_find_files_with_extensions(temp_fs: str) -> None:
    """Test finding files with specific extensions."""
    extensions = [".json"]
    base_dir = os.path.join(temp_fs, "rules")
    expected_file_count = 2

    found = utils.find_files(base_dir, extensions=extensions, relative_to=temp_fs)
    paths = sorted([f["path"] for f in found])
    expected_paths = sorted(
        [
            os.path.join("rules", "rule_a.json"),
            os.path.join("rules", "tier1", "rule_c.json"),
        ]
    )
    assert paths == expected_paths  # nosec
    assert len(found) == expected_file_count  # nosec

    mock_logger.info.assert_called_once_with("found_files", len=expected_file_count)


def test_find_files_all_non_excluded_files(temp_fs: str) -> None:
    """Test finding all files that are not excluded by default."""
    base_dir = os.path.join(temp_fs, "rules")
    expected_file_count = 4

    found = utils.find_files(base_dir, extensions=None, relative_to=temp_fs)
    paths = sorted([f["path"] for f in found])
    expected_paths = sorted(
        [
            os.path.join("rules", "rule_a.json"),
            os.path.join("rules", "rule_b.yaml"),
            os.path.join("rules", "tier1", "rule_c.json"),
            os.path.join("rules", "tier2", "rule_d.txt"),
        ]
    )
    assert paths == expected_paths  # nosec
    assert len(found) == expected_file_count  # nosec

    mock_logger.info.assert_called_once_with("found_files", len=expected_file_count)


def test_find_files_no_match(temp_fs: str) -> None:
    """Test finding no files when no extensions match."""
    base_dir = os.path.join(temp_fs, "rules")

    found = utils.find_files(base_dir, extensions=[".none"])
    assert found == []  # nosec

    mock_logger.info.assert_called_once_with("found_files", len=0)


# --- Tests for find_rule_files ---
def test_find_rule_files_success(temp_fs: str) -> None:
    """Test finding all rule files successfully."""
    expected_file_count = 4
    found = utils.find_rule_files(temp_fs)
    paths = sorted([f["path"] for f in found])
    expected_paths = sorted(
        [
            os.path.join("rules", "rule_a.json"),
            os.path.join("rules", "rule_b.yaml"),
            os.path.join("rules", "tier1", "rule_c.json"),
            os.path.join("rules", "tier2", "rule_d.txt"),
        ]
    )
    assert paths == expected_paths  # nosec
    assert len(found) == expected_file_count  # nosec


def test_find_rule_files_dir_not_found(temp_fs: str) -> None:
    """Test that a warning is logged when the rules directory is not found."""
    non_existent_dir = "nonexistent_rules"
    rules_path = os.path.join(temp_fs, non_existent_dir)

    found = utils.find_rule_files(temp_fs, rules_dir=non_existent_dir)
    assert found == []  # nosec
    mock_logger.warning.assert_called_once_with(
        "rules_directory_not_found", rules_path=rules_path
    )
