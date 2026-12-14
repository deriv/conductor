"""Tests for the Zen Engine validator."""

import json
from collections.abc import Generator
from typing import Any
from unittest.mock import MagicMock, mock_open, patch

import pytest

# Import the module to be tested.
# ADJUST THIS IMPORT to match your actual file name/path.
from business_rules.tools.zen_engine import validator

# --- Fixtures & Mocks ---


@pytest.fixture(autouse=True)
def mock_path_allowed() -> Generator[None]:
    """Bypass the temp-dir path allowlist check so tests can use fake paths."""
    with patch.object(validator, "_is_path_allowed", return_value=True):
        yield


@pytest.fixture
def mock_zen_engine() -> Generator[MagicMock]:
    """Mock the ZenEngine class."""
    with patch("zen.ZenEngine") as mock:
        engine_instance = MagicMock()
        mock.return_value = engine_instance
        yield mock


@pytest.fixture
def mock_utils() -> Generator[MagicMock]:
    """Mock the utils module, specifically add_issue side effects."""
    with patch("business_rules.tools.zen_engine.validator.add_issue") as mock_add:
        # Define side_effect to actually append to the list so logic downstream works
        def side_effect(issues_list: list, path: str, level: str, msg: str) -> None:
            issues_list.append({"level": level, "message": msg, "file": path})

        mock_add.side_effect = side_effect
        yield mock_add


@pytest.fixture
def mock_validators() -> Generator[dict[str, MagicMock]]:
    """Mock all the imported validator functions."""
    with (
        patch(
            "business_rules.tools.zen_engine.validator.run_best_practice_validator"
        ) as bp,
        patch("business_rules.tools.zen_engine.validator.validate_test_coverage") as tc,
        patch(
            "business_rules.tools.zen_engine.validator.validate_rule_level_coverage"
        ) as rlc,
        patch("business_rules.tools.zen_engine.validator.validate_yaml_files") as vy,
        patch(
            "business_rules.tools.zen_engine.validator.check_forbidden_patterns"
        ) as cfp,
        patch("business_rules.tools.zen_engine.validator.validate_file_sizes") as vfs,
        patch(
            "business_rules.tools.zen_engine.validator.ZenEngineTestRunner"
        ) as test_runner,
    ):
        # Mock the test runner to return a passing test by default
        mock_runner_instance = MagicMock()
        mock_runner_instance.run_tests.return_value = True
        test_runner.return_value = mock_runner_instance

        yield {
            "best_practice": bp,
            "test_coverage": tc,
            "rule_coverage": rlc,
            "yaml": vy,
            "forbidden": cfp,
            "file_sizes": vfs,
            "test_runner": test_runner,
        }


# --- Tests for validate_rules_file ---


def test_validate_rules_file_success(
    mock_zen_engine: MagicMock,
    mock_utils: MagicMock,
    mock_validators: dict[str, MagicMock],
) -> None:
    """Test a completely valid file."""
    valid_content = json.dumps(
        {"contentType": "application/vnd.gorules.decision", "nodes": []}
    )

    with patch("builtins.open", mock_open(read_data=valid_content)):
        result = validator.validate_rules_file("rules.json")

    assert result["status"] == "success"  # nosec

    assert len(result["issues"]) == 1  # nosec
    assert result["issues"][0]["level"] == "info"  # nosec
    assert "valid Zen/GoRules JSON" in result["issues"][0]["message"]  # nosec

    # Ensure ZenEngine was initialized and used
    mock_zen_engine.assert_called_once()
    mock_zen_engine.return_value.get_decision.assert_called_with("decision")


def test_validate_rules_file_not_found(mock_utils: MagicMock) -> None:
    """Test file not found exception."""
    with patch("builtins.open", side_effect=FileNotFoundError):
        result = validator.validate_rules_file("missing.json")

    assert result["status"] == "error"  # nosec
    assert result["issues"][0]["message"] == "File not found at path missing.json"  # nosec


def test_validate_rules_file_invalid_json(mock_utils: MagicMock) -> None:
    """Test malformed JSON."""
    with patch("builtins.open", mock_open(read_data="{ invalid json")):
        result = validator.validate_rules_file("bad.json")

    assert result["status"] == "error"  # nosec
    assert "Invalid JSON format" in result["issues"][0]["message"]  # nosec
    mock_utils.assert_called()


def test_validate_rules_file_missing_content_type(
    mock_utils: MagicMock,
    mock_zen_engine: MagicMock,
    mock_validators: dict[str, MagicMock],
) -> None:
    """Test valid JSON but missing/wrong contentType."""
    content = json.dumps({"some": "data"})  # Missing contentType

    with patch("builtins.open", mock_open(read_data=content)):
        result = validator.validate_rules_file("rules.json")

    # It should still attempt ZenEngine, but we expect an issue added for contentType
    assert any(
        "missing required `contentType`" in i["message"] for i in result["issues"]
    )  # nosec
    # If allow_issue sets error, status should be error
    assert result["status"] == "error"  # nosec


def test_validate_rules_file_zen_engine_error(
    mock_utils: MagicMock, mock_zen_engine: MagicMock
) -> None:
    """Test when ZenEngine throws an exception (invalid structure)."""
    valid_content = json.dumps({"contentType": "application/vnd.gorules.decision"})

    # Mock engine throwing exception
    mock_zen_engine.return_value.get_decision.side_effect = Exception("Graph error")

    with patch("builtins.open", mock_open(read_data=valid_content)):
        result = validator.validate_rules_file("rules.json")

    assert result["status"] == "error"  # nosec
    assert "Invalid Zen/GoRules structure" in result["issues"][0]["message"]  # nosec


def test_validate_rules_file_best_practice_warning(
    mock_zen_engine: MagicMock,
    mock_utils: MagicMock,
    mock_validators: dict[str, MagicMock],
) -> None:
    """Test when best practice validator adds a warning."""
    valid_content = json.dumps({"contentType": "application/vnd.gorules.decision"})

    # Define side effect for best practice validator to add a warning
    def warn_side_effect(data: dict[str, Any], issues: list, path: str) -> None:
        issues.append({"level": "warning", "message": "Unused input", "file": path})

    mock_validators["best_practice"].side_effect = warn_side_effect

    with patch("builtins.open", mock_open(read_data=valid_content)):
        result = validator.validate_rules_file("rules.json")

    assert result["status"] == "warning"  # nosec
    assert result["issues"][0]["level"] == "warning"  # nosec


# --- Tests for validate_project ---


@patch("business_rules.tools.zen_engine.validator.find_rule_files")
def test_validate_project_no_files(mock_find: MagicMock, mock_utils: MagicMock) -> None:
    """Test project validation with no rule files."""
    mock_find.return_value = []

    result = validator.validate_project(".")

    assert result["status"] == "warning"  # nosec
    assert "No rule files found" in result["issues"][0]["message"]  # nosec


@patch("business_rules.tools.zen_engine.validator.find_rule_files")
@patch(
    "business_rules.tools.zen_engine.validator.validate_rules_file"
)  # Mock the individual file validator
def test_validate_project_success(
    mock_validate_file: MagicMock,
    mock_find: MagicMock,
    mock_validators: dict[str, MagicMock],
    mock_utils: MagicMock,
) -> None:
    """Test successful project validation."""
    mock_find.return_value = [{"path": "rule1.json", "full_path": "/abs/rule1.json"}]

    # Mock validate_rules_file to return success
    mock_validate_file.return_value = {"status": "success", "issues": []}

    result = validator.validate_project(".")

    assert result["status"] == "success"  # nosec
    mock_validators["test_coverage"].assert_called_once()
    mock_validators["yaml"].assert_called_once()


@patch("business_rules.tools.zen_engine.validator.find_rule_files")
@patch("business_rules.tools.zen_engine.validator.validate_rules_file")
def test_validate_project_aggregation_error(
    mock_validate_file: MagicMock,
    mock_find: MagicMock,
    mock_validators: dict[str, MagicMock],
    mock_utils: MagicMock,
) -> None:
    """Test that one file error causes project error."""
    mock_find.return_value = [
        {"path": "rule1.json", "full_path": "/abs/rule1.json"},
        {"path": "rule2.json", "full_path": "/abs/rule2.json"},
    ]

    # First file success, second file error
    mock_validate_file.side_effect = [
        {"status": "success", "issues": []},
        {"status": "error", "issues": [{"level": "error", "message": "Bad logic"}]},
    ]

    result = validator.validate_project(".")

    assert result["status"] == "error"  # nosec
    assert any("Bad logic" in i["message"] for i in result["issues"])  # nosec


@patch("business_rules.tools.zen_engine.validator.find_rule_files")
@patch("business_rules.tools.zen_engine.validator.validate_rules_file")
def test_validate_project_coverage_failure(
    mock_validate_file: MagicMock,
    mock_find: MagicMock,
    mock_validators: dict[str, MagicMock],
    mock_utils: MagicMock,
) -> None:
    """Test where files are valid, but coverage fails (project level)."""
    mock_find.return_value = [{"path": "rule1.json", "full_path": "/abs/rule1.json"}]
    mock_validate_file.return_value = {"status": "success", "issues": []}

    # Coverage validator adds an error issue
    def coverage_side_effect(base_dir: str, issues: list) -> None:
        issues.append({"level": "error", "message": "Low coverage"})

    mock_validators["test_coverage"].side_effect = coverage_side_effect

    result = validator.validate_project(".")

    assert result["status"] == "error"  # nosec
    assert any("Low coverage" in i["message"] for i in result["issues"])  # nosec
