"""Tests for the BuildShip validator tool."""

from unittest.mock import MagicMock, mock_open

import pytest

from api_builder.tools import buildship_validator
from api_builder.tools.buildship_validator import (
    validate_buildship_directory,
    validate_buildship_file,
)
from src.utils.routed_command import RoutedCommandResult


@pytest.fixture
def mock_routed_tmp_command(
    monkeypatch: pytest.MonkeyPatch,
) -> MagicMock:
    """Mock run_routed_tmp_command."""
    mock = MagicMock()
    monkeypatch.setattr(buildship_validator, "run_routed_tmp_command", mock)
    return mock


@pytest.fixture
def mock_os_path(
    monkeypatch: pytest.MonkeyPatch,
) -> dict[str, MagicMock]:
    """Mock os.path functions."""
    mock_exists = MagicMock(return_value=True)
    mock_isdir = MagicMock(return_value=True)
    mock_abspath = MagicMock(return_value="/abs/path/to/file.json")
    mock_dirname = MagicMock(return_value="/abs/path/to")

    monkeypatch.setattr("os.path.exists", mock_exists)
    monkeypatch.setattr("os.path.isdir", mock_isdir)
    monkeypatch.setattr("os.path.abspath", mock_abspath)
    monkeypatch.setattr("os.path.dirname", mock_dirname)
    # The allowlist check resolves real filesystem paths, which the
    # fake paths used throughout these tests don't satisfy; bypass it here
    # since it's covered separately by its own dedicated tests.
    monkeypatch.setattr(buildship_validator, "_is_path_allowed", lambda _path: True)
    # Quote-escaping scans the real filesystem via os.walk/os.path.isfile,
    # which the fake directories used here don't exist on; it's covered by
    # its own dedicated tests, so keep it a no-op here.
    monkeypatch.setattr(
        buildship_validator,
        "validate_json_quote_escaping",
        MagicMock(return_value={"status": "success", "issues": [], "output": ""}),
    )

    return {
        "exists": mock_exists,
        "isdir": mock_isdir,
        "abspath": mock_abspath,
        "dirname": mock_dirname,
    }


# ==========================================
# Tests for validate_buildship_file
# ==========================================


def test_validate_buildship_file_not_found(
    monkeypatch: pytest.MonkeyPatch,
    mock_os_path: dict[str, MagicMock],
) -> None:
    """Test validation when file does not exist."""
    mock_os_path["exists"].return_value = False

    result = validate_buildship_file("nonexistent.json")

    assert result["status"] == "error"  # nosec
    assert "File not found" in result["issues"][0]["message"]  # nosec


def test_validate_buildship_file_invalid_extension(
    mock_os_path: dict[str, MagicMock],
) -> None:
    """Test validation when file is not a JSON file."""
    result = validate_buildship_file("script.js")

    assert result["status"] == "error"  # nosec
    assert "File is not a JSON file" in result["issues"][0]["message"]  # nosec


def test_validate_buildship_file_invalid_json_syntax(
    monkeypatch: pytest.MonkeyPatch, mock_os_path: dict[str, MagicMock]
) -> None:
    """Test validation when file contains invalid JSON."""
    # Mock open to throw JSONDecodeError when read
    # We simulate this by providing content that fails json.load
    invalid_json = "{"

    with monkeypatch.context() as m:
        m.setattr("builtins.open", mock_open(read_data=invalid_json))
        # json.load calls .read(), checking syntax logic relies on json.load failing

        result = validate_buildship_file("invalid.json")

    assert result["status"] == "error"  # nosec
    assert "Invalid JSON format" in result["issues"][0]["message"]  # nosec


def test_validate_buildship_file_success(
    monkeypatch: pytest.MonkeyPatch,
    mock_os_path: dict[str, MagicMock],
    mock_routed_tmp_command: MagicMock,
) -> None:
    """Test successful validation via routed command execution."""
    # Mock valid JSON read
    with monkeypatch.context() as m:
        m.setattr("builtins.open", mock_open(read_data="{}"))

        mock_routed_tmp_command.return_value = RoutedCommandResult(
            stdout="All tests passed", stderr="", returncode=0
        )

        result = validate_buildship_file("valid.json")

    assert result["status"] == "success"  # nosec
    assert len(result["issues"]) == 1  # nosec
    assert result["issues"][0]["level"] == "info"  # nosec
    assert "BuildShip file validation successful" in result["issues"][0]["message"]  # nosec


def test_validate_buildship_file_subprocess_failure_output(
    monkeypatch: pytest.MonkeyPatch,
    mock_os_path: dict[str, MagicMock],
    mock_routed_tmp_command: MagicMock,
) -> None:
    """Test validation where routed command returns error code and error messages."""
    with monkeypatch.context() as m:
        m.setattr("builtins.open", mock_open(read_data="{}"))

        error_msg = "Error: Trigger node missing"
        mock_routed_tmp_command.return_value = RoutedCommandResult(
            stdout=error_msg, stderr="", returncode=1
        )

        result = validate_buildship_file("error.json")

    assert result["status"] == "error"  # nosec
    assert result["issues"][0]["message"] == error_msg  # nosec


def test_validate_buildship_file_no_tests_found(
    monkeypatch: pytest.MonkeyPatch,
    mock_os_path: dict[str, MagicMock],
    mock_routed_tmp_command: MagicMock,
) -> None:
    """Test validation where routed command returns 0 but says no tests found (warning)."""
    with monkeypatch.context() as m:
        m.setattr("builtins.open", mock_open(read_data="{}"))

        mock_routed_tmp_command.return_value = RoutedCommandResult(
            stdout="No test files found", stderr="", returncode=0
        )

        result = validate_buildship_file("empty.json")

    assert result["status"] == "warning"  # nosec
    assert "No test files found" in result["issues"][0]["message"]  # nosec


def test_validate_buildship_file_command_missing(
    monkeypatch: pytest.MonkeyPatch,
    mock_os_path: dict[str, MagicMock],
    mock_routed_tmp_command: MagicMock,
) -> None:
    """Test when bs-node-test-suite is not installed."""
    with monkeypatch.context() as m:
        m.setattr("builtins.open", mock_open(read_data="{}"))

        mock_routed_tmp_command.return_value = RoutedCommandResult(
            stdout="Command not found: bs-node-test-suite",
            stderr="",
            returncode=127,
        )

        result = validate_buildship_file("valid.json")

    assert result["status"] == "error"  # nosec
    assert "bs-node-test-suite command not found" in result["issues"][0]["message"]  # nosec


def test_validate_buildship_file_unexpected_exception(
    monkeypatch: pytest.MonkeyPatch,
    mock_os_path: dict[str, MagicMock],
    mock_routed_tmp_command: MagicMock,
) -> None:
    """Test unexpected generic exception during routed command execution."""
    with monkeypatch.context() as m:
        m.setattr("builtins.open", mock_open(read_data="{}"))

        mock_routed_tmp_command.side_effect = Exception("Random crash")

        result = validate_buildship_file("valid.json")

    assert result["status"] == "error"  # nosec
    assert "Unexpected error during validation" in result["issues"][0]["message"]  # nosec


# ==========================================
# Tests for validate_buildship_directory
# ==========================================


def test_validate_buildship_dir_not_found(mock_os_path: dict[str, MagicMock]) -> None:
    """Test directory validation when path does not exist."""
    mock_os_path["exists"].return_value = False

    result = validate_buildship_directory("/bad/path")

    assert result["status"] == "error"  # nosec
    assert "Directory not found" in result["issues"][0]["message"]  # nosec


def test_validate_buildship_dir_not_directory(
    mock_os_path: dict[str, MagicMock],
) -> None:
    """Test validation when path exists but is not a directory."""
    mock_os_path["exists"].return_value = True
    mock_os_path["isdir"].return_value = False

    result = validate_buildship_directory("/path/to/file")

    assert result["status"] == "error"  # nosec
    assert "Path is not a directory" in result["issues"][0]["message"]  # nosec


def test_validate_buildship_dir_success_parsing(
    mock_os_path: dict[str, MagicMock], mock_routed_tmp_command: MagicMock
) -> None:
    """Test directory validation success and correct file counting."""
    # Output simulating finding multiple files
    output_log = """
    Found 5 JSON test file(s)
    Found 3 TypeScript test file(s)
    ... running tests ...
    All tests passed
    """

    mock_routed_tmp_command.return_value = RoutedCommandResult(
        stdout=output_log, stderr="", returncode=0
    )

    result = validate_buildship_directory("/good/dir")

    assert result["status"] == "success"  # nosec
    VALIDATED_FILES = 8
    assert result["files_validated"] == VALIDATED_FILES  # nosec
    assert "Validated 8 file(s)" in result["issues"][0]["message"]  # nosec


def test_validate_buildship_dir_parsing_malformed_counts(
    mock_os_path: dict[str, MagicMock], mock_routed_tmp_command: MagicMock
) -> None:
    """Test parsing robustness when numbers are weird or missing."""
    # Output where extraction might fail gracefully
    output_log = """
    Found JSON test file(s) (malformed line)
    Found 2 TypeScript test file(s)
    All tests passed
    """

    mock_routed_tmp_command.return_value = RoutedCommandResult(
        stdout=output_log, stderr="", returncode=0
    )

    result = validate_buildship_directory("/good/dir")

    # It should catch the 2 TS files, but fail to parse the JSON line (0)
    VALIDATED_FILES = 2
    assert result["files_validated"] == VALIDATED_FILES  # nosec
    assert result["status"] == "success"  # nosec


def test_validate_buildship_dir_failure(
    mock_os_path: dict[str, MagicMock], mock_routed_tmp_command: MagicMock
) -> None:
    """Test directory validation failure parsing."""
    output_log = """
    Found 1 JSON test file(s)
    Error: Schema validation failed in file A
    Failed: Logic error in file B
    """

    # validate_buildship_directory runs both bs-node-test-suite and
    # git-manager; only the first (bs-node-test-suite) call should report
    # the errors under test here, so give the second a clean result.
    mock_routed_tmp_command.side_effect = [
        RoutedCommandResult(stdout=output_log, stderr="", returncode=1),
        RoutedCommandResult(stdout="", stderr="", returncode=0),
    ]

    result = validate_buildship_directory("/bad/dir")

    assert result["status"] == "error"  # nosec
    ISSUES_COUNT = 2
    assert len(result["issues"]) == ISSUES_COUNT  # nosec
    assert "Schema validation failed" in result["issues"][0]["message"]  # nosec
    assert "Logic error" in result["issues"][1]["message"]  # nosec


def test_validate_buildship_dir_fallback_error_msg(
    mock_os_path: dict[str, MagicMock], mock_routed_tmp_command: MagicMock
) -> None:
    """Test parsing when no specific 'error'/'failed' lines are found but return code is 1."""
    mock_routed_tmp_command.return_value = RoutedCommandResult(
        stdout="Something went wrong ambiguously", stderr="", returncode=1
    )

    result = validate_buildship_directory("/bad/dir")

    assert result["status"] == "error"  # nosec
    assert "Validation failed: Something went wrong" in result["issues"][0]["message"]  # nosec
