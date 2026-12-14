"""Tests for the Zen Engine syntax validator."""

import os
from typing import Any
from unittest.mock import MagicMock, call, mock_open, patch

import pytest
import yaml

# --- Imports ---
# Adjust the import path to match your actual project structure
try:
    import business_rules.tools.zen_engine.syntax_validator as validator

    validate_yaml_files = validator.validate_yaml_files
    check_forbidden_patterns = validator.check_forbidden_patterns
    validate_file_sizes = validator.validate_file_sizes
    FORBIDDEN_PATTERNS = validator.FORBIDDEN_PATTERNS
    MAX_FILE_SIZE_BYTES = validator.MAX_FILE_SIZE_BYTES
except ImportError:
    pytest.skip(
        "Could not import the functions for testing.",
        allow_module_level=True,
    )


@pytest.fixture
def mock_dependencies(mocker: MagicMock) -> dict[str, MagicMock]:
    """Fixture to mock all utility dependencies (add_issue, find_files, logger)."""
    mock_add_issue = mocker.patch(
        "business_rules.tools.zen_engine.syntax_validator.add_issue"
    )
    mock_find_files = mocker.patch(
        "business_rules.tools.zen_engine.syntax_validator.find_files", autospec=True
    )
    mock_logger = mocker.patch(
        "business_rules.tools.zen_engine.syntax_validator.logger"
    )
    return {
        "add_issue": mock_add_issue,
        "find_files": mock_find_files,
        "logger": mock_logger,
    }


@pytest.fixture
def issues_list() -> list[dict[str, Any]]:
    """Fixture for an empty list to collect issues."""
    return []


# --- Test validate_yaml_files ---


@patch("business_rules.tools.zen_engine.syntax_validator.yaml.safe_load")
@patch("business_rules.tools.zen_engine.syntax_validator.open", new_callable=mock_open)
def test_validate_yaml_files_no_files(
    mock_file: MagicMock,
    mock_safe_load: MagicMock,
    mock_dependencies: dict[str, MagicMock],
    issues_list: list[dict[str, Any]],
) -> None:
    """Tests when no YAML files are found."""
    mock_dependencies["find_files"].return_value = []

    validate_yaml_files("/test_project", issues_list)

    mock_dependencies["find_files"].assert_called_once_with(
        "/test_project", [".yaml", ".yml"]
    )
    mock_dependencies["logger"].info.assert_called_with(
        "no_yaml_files_found_to_validate"
    )
    mock_safe_load.assert_not_called()
    assert not issues_list  # nosec


@patch("business_rules.tools.zen_engine.syntax_validator.yaml.safe_load")
@patch("business_rules.tools.zen_engine.syntax_validator.open", new_callable=mock_open)
def test_validate_yaml_files_all_valid(
    mock_file: MagicMock,
    mock_safe_load: MagicMock,
    mock_dependencies: dict[str, MagicMock],
    issues_list: list[dict[str, Any]],
) -> None:
    """Tests when all YAML files are valid."""
    yaml_files = [{"path": "file1.yaml"}, {"path": "folder/file2.yml"}]
    mock_dependencies["find_files"].return_value = yaml_files
    mock_safe_load.return_value = {"key": "value"}
    expected_call_count = 2

    validate_yaml_files("/test_project", issues_list)

    assert mock_safe_load.call_count == expected_call_count  # nosec
    mock_dependencies["add_issue"].assert_not_called()
    assert mock_dependencies["logger"].info.call_args_list[-1] == call(
        "all_yaml_files_are_valid"
    )  # nosec
    assert not issues_list  # nosec


@patch("business_rules.tools.zen_engine.syntax_validator.yaml.safe_load")
@patch("business_rules.tools.zen_engine.syntax_validator.open", new_callable=mock_open)
def test_validate_yaml_files_invalid_yaml(
    mock_file: MagicMock,
    mock_safe_load: MagicMock,
    mock_dependencies: dict[str, MagicMock],
    issues_list: list[dict[str, Any]],
) -> None:
    """Tests case with one invalid YAML file."""
    yaml_files = [{"path": "file1.yaml"}, {"path": "invalid.yml"}]
    mock_dependencies["find_files"].return_value = yaml_files

    # file1 is valid, invalid.yml raises YAMLError
    mock_safe_load.side_effect = [
        {"key": "value"},
        yaml.YAMLError("Parse error message"),
    ]

    validate_yaml_files("/test_project", issues_list)

    mock_dependencies["add_issue"].assert_called_once_with(
        issues_list,
        os.path.join("/test_project", "invalid.yml"),
        "error",
        "Invalid YAML format: Parse error message",
    )


# --- Test check_forbidden_patterns ---


def setup_check_forbidden_patterns_mocks(
    mock_dependencies: dict[str, MagicMock], rule_files_list: list[dict[str, str]]
) -> None:
    """Set up mocks for check_forbidden_patterns."""
    mock_dependencies["find_files"].return_value = rule_files_list


def test_check_forbidden_patterns_no_files(
    mock_dependencies: dict[str, MagicMock], issues_list: list[dict[str, Any]]
) -> None:
    """Tests when no rule files are found."""
    setup_check_forbidden_patterns_mocks(mock_dependencies, [])

    check_forbidden_patterns("/test_project", issues_list)

    mock_dependencies["find_files"].assert_called_once_with("/test_project", [".json"])
    mock_dependencies["logger"].info.assert_called_with("no_rule_files_found_to_check")
    assert not issues_list  # nosec


@patch("business_rules.tools.zen_engine.syntax_validator.open", new_callable=mock_open)
def test_check_forbidden_patterns_with_match(
    mock_file: MagicMock,
    mock_dependencies: dict[str, MagicMock],
    issues_list: list[dict[str, Any]],
) -> None:
    """Tests when a forbidden pattern is found (e.g., 'secret')."""
    rule_path = "rule_with_secret.json"
    setup_check_forbidden_patterns_mocks(mock_dependencies, [{"path": rule_path}])

    # Contains 'secret' followed by ':'
    content = '{\n"key": "some value",\n"secret": "my-token-123"\n}'
    mock_file.return_value.read.return_value = content

    check_forbidden_patterns("/test_project", issues_list)

    mock_dependencies["add_issue"].assert_called_once_with(
        issues_list,
        os.path.join("/test_project", rule_path),
        "error",
        f"Forbidden pattern '{FORBIDDEN_PATTERNS[1]}' found.",
    )


@patch("business_rules.tools.zen_engine.syntax_validator.open", new_callable=mock_open)
def test_check_forbidden_patterns_in_description_ignored(
    mock_file: MagicMock,
    mock_dependencies: dict[str, MagicMock],
    issues_list: list[dict[str, Any]],
) -> None:
    """Tests that matches within '_description' are ignored."""
    setup_check_forbidden_patterns_mocks(
        mock_dependencies, [{"path": "rule_desc.json"}]
    )

    # Contains "secret" but on the line with "_description"
    content = '{\n"_description": "This rule uses a secret token for illustration",\n"key": "safe"\n}'
    mock_file.return_value.read.return_value = content

    check_forbidden_patterns("/test_project", issues_list)

    mock_dependencies["add_issue"].assert_not_called()
    assert not issues_list  # nosec


@patch("business_rules.tools.zen_engine.syntax_validator.open", new_callable=mock_open)
def test_check_forbidden_patterns_multiple_matches(
    mock_file: MagicMock,
    mock_dependencies: dict[str, MagicMock],
    issues_list: list[dict[str, Any]],
) -> None:
    """Tests when multiple forbidden patterns are found in the same file."""
    rule_path = "multi_bad.json"
    setup_check_forbidden_patterns_mocks(mock_dependencies, [{"path": rule_path}])
    expected_call_count = 2

    # Contains a token and a secret
    content = '{\n"api_key": "xyz123",\n"secret": "s-123",\n"data": "safe"\n}'
    mock_file.return_value.read.return_value = content

    check_forbidden_patterns("/test_project", issues_list)

    # Should call add_issue for both 'api_key\s*[:=]' and 'secret\s*[:=]'
    assert mock_dependencies["add_issue"].call_count == expected_call_count  # nosec

    # Verify specific calls
    # Note: We check against specific list indices based on source FORBIDDEN_PATTERNS
    # "api_key\s*[:=]" is index 3, "secret\s*[:=]" is index 1
    expected_calls = [
        call(
            issues_list,
            os.path.join("/test_project", rule_path),
            "error",
            f"Forbidden pattern '{FORBIDDEN_PATTERNS[3]}' found.",
        ),
        call(
            issues_list,
            os.path.join("/test_project", rule_path),
            "error",
            f"Forbidden pattern '{FORBIDDEN_PATTERNS[1]}' found.",
        ),
    ]

    # Verification loop
    for expected_call in expected_calls:
        assert expected_call in mock_dependencies["add_issue"].call_args_list  # nosec


# --- Test validate_file_sizes ---


def setup_validate_file_sizes_mocks(
    mock_dependencies: dict[str, MagicMock], rule_files_list: list[dict[str, str]]
) -> None:
    """Set up mocks for validate_file_sizes."""
    mock_dependencies["find_files"].return_value = rule_files_list


@patch("business_rules.tools.zen_engine.syntax_validator.os.path.getsize")
def test_validate_file_sizes_within_limit(
    mock_getsize: MagicMock,
    mock_dependencies: dict[str, MagicMock],
    issues_list: list[dict[str, Any]],
) -> None:
    """Tests when file size is within the limit."""
    rule_files = [{"path": "small.json"}, {"path": "small2.json"}]
    setup_validate_file_sizes_mocks(mock_dependencies, rule_files)
    expected_call_count = 2

    # Set sizes well below the limit
    mock_getsize.side_effect = [1024, MAX_FILE_SIZE_BYTES - 1]

    validate_file_sizes("/test_project", issues_list)

    assert mock_getsize.call_count == expected_call_count  # nosec
    mock_dependencies["add_issue"].assert_not_called()
    assert not issues_list  # nosec


@patch("business_rules.tools.zen_engine.syntax_validator.os.path.getsize")
def test_validate_file_sizes_exceeds_limit(
    mock_getsize: MagicMock,
    mock_dependencies: dict[str, MagicMock],
    issues_list: list[dict[str, Any]],
) -> None:
    """Tests when file size exceeds the limit."""
    rule_path = "large.json"
    rule_files = [{"path": rule_path}]
    setup_validate_file_sizes_mocks(mock_dependencies, rule_files)

    # Set size to 1 byte over the limit
    exceeding_size = MAX_FILE_SIZE_BYTES + 1
    mock_getsize.return_value = exceeding_size

    validate_file_sizes("/test_project", issues_list)

    mock_dependencies["add_issue"].assert_called_once()
    args, _ = mock_dependencies["add_issue"].call_args
    assert args[2] == "error"  # nosec
    assert "File exceeds 5MB limit (size: 5.00MB)." in args[3]  # nosec


@patch(
    "business_rules.tools.zen_engine.syntax_validator.os.path.getsize",
    side_effect=FileNotFoundError,
)
def test_validate_file_sizes_file_not_found(
    mock_getsize: MagicMock,
    mock_dependencies: dict[str, MagicMock],
    issues_list: list[dict[str, Any]],
) -> None:
    """Tests when FileNotFoundError is encountered during size check."""
    setup_validate_file_sizes_mocks(mock_dependencies, [{"path": "missing.json"}])

    validate_file_sizes("/test_project", issues_list)

    mock_dependencies["add_issue"].assert_not_called()
    mock_dependencies["logger"].error.assert_called()
    assert not issues_list  # nosec
