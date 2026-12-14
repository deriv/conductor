"""Unit tests for file_system.py."""

import base64
import os
import types
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from pytest_mock import MockerFixture

import src.tools.file_system_allowed_paths as shared_file_system

business_rules = types.SimpleNamespace(
    tools=types.SimpleNamespace(file_system=shared_file_system)
)

# =============================
# CONSTANTS
# =============================

TOTAL_LINES = 3
LINES_READ = 2
START_LINE = 2
MAX_LINES = 2
TOKEN_COUNT = 14
MAX_TOKEN_LENGTH = 15

# =============================
# FIXTURES
# =============================

from tests.conftest import restore_attrs, wrap_async_attrs

_FS_TOOLS = (
    "read_text_file",
    "search_files",
    "write_file",
    "edit_file",
    "get_file_info",
    "move_file",
    "delete_file",
    "create_directory",
    "list_directory_with_sizes",
    "directory_tree",
)


@pytest.fixture(autouse=True)
def _drive_fs_tools():
    originals = wrap_async_attrs(shared_file_system, *_FS_TOOLS)
    yield
    restore_attrs(shared_file_system, originals)


@pytest.fixture
def mock_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Mock settings to use the tmp_path as the allowed directory."""
    monkeypatch.setattr(
        business_rules.tools.file_system.settings,
        "ALLOWED_PATHS",
        str(tmp_path),
    )
    monkeypatch.setattr(
        business_rules.tools.file_system.settings, "MAX_TOKEN_LENGTH", 1000
    )


@pytest.fixture
def mock_encoder() -> MagicMock:
    """Create a mock tiktoken encoder."""
    mock_enc = MagicMock()
    mock_enc.encode.side_effect = lambda s: [0] * len(s)
    return mock_enc


@pytest.fixture(autouse=True)
def mock_tiktoken(mocker: MockerFixture, mock_encoder: MagicMock) -> MagicMock:
    """Auto-mock tiktoken.get_encoding globally.

    We patch 'tiktoken.get_encoding' directly because the module is imported
    globally in the source.
    """
    return mocker.patch(
        "tiktoken.get_encoding",
        return_value=mock_encoder,
    )


@pytest.fixture(autouse=True)
def grant_write_access(mocker: MockerFixture) -> MagicMock:
    """Grant write-level access so @require_access-guarded tools run in tests."""
    return mocker.patch("src.tools.authz._get_access_level", return_value="write")


@pytest.fixture
def disallowed_path(tmp_path: Path) -> Path:
    """Return a path that is outside the allowed tmp_path."""
    return Path.home() / "cursor-disallowed-test"


# =============================
# TESTS
# =============================


@pytest.mark.usefixtures("mock_settings")
class TestSecurity:
    """Tests for the _is_path_allowed security check."""

    def test_allowed_path(self, tmp_path: Path) -> None:
        """Test that a path within the allowed directory is permitted."""
        assert (
            business_rules.tools.file_system._is_path_allowed(
                str(tmp_path / "test.txt")
            )
            is True
        )  # nosec

    def test_allowed_subdir_path(self, tmp_path: Path) -> None:
        """Test that a path in a subdirectory of the allowed directory is permitted."""
        assert (
            business_rules.tools.file_system._is_path_allowed(
                str(tmp_path / "subdir" / "test.txt")
            )
            is True
        )  # nosec

    def test_allowed_dir_itself(self, tmp_path: Path) -> None:
        """Test that the allowed directory itself is a valid path."""
        assert business_rules.tools.file_system._is_path_allowed(str(tmp_path)) is True  # nosec

    def test_disallowed_path(self, disallowed_path: Path) -> None:
        """Test that a path outside the allowed directory is not permitted."""
        naughty_file = disallowed_path / "naughty.txt"
        assert (
            business_rules.tools.file_system._is_path_allowed(str(naughty_file))
            is False
        )  # nosec

    def test_disallowed_root_path(self) -> None:
        """Test that the root path is not permitted."""
        assert business_rules.tools.file_system._is_path_allowed("/") is False  # nosec

    def test_disallowed_path_traversal(
        self, tmp_path: Path, disallowed_path: Path
    ) -> None:
        """Test that path traversal attempts are not permitted."""
        traversal_path = tmp_path / os.path.relpath(
            disallowed_path / "naughty.txt",
            start=tmp_path,
        )
        assert (
            business_rules.tools.file_system._is_path_allowed(str(traversal_path))
            is False
        )  # nosec

    def test_disallowed_relative_path(self) -> None:
        """Test that relative paths are not permitted."""
        assert (
            business_rules.tools.file_system._is_path_allowed("some_file.txt") is False
        )  # nosec


@pytest.mark.usefixtures("mock_settings")
class TestReadTextFile:
    """Tests for the read_text_file function."""

    def test_read_disallowed_path(self, disallowed_path: Path) -> None:
        """Test that reading from a disallowed path is not permitted."""
        result = business_rules.tools.file_system.read_text_file(
            str(disallowed_path / "file.txt"), 1, 0
        )
        assert "error" in result and "Access denied" in result["error"]  # nosec

    def test_read_file_not_found(self, tmp_path: Path) -> None:
        """Test that a FileNotFoundError is handled gracefully."""
        result = business_rules.tools.file_system.read_text_file(
            str(tmp_path / "nonexistent.txt"), 1, 0
        )
        assert "error" in result and (
            "File not found" in result["error"] or "No such file" in result["error"]
        )  # nosec

    def test_read_tiktoken_error(self, tmp_path: Path, mocker: MockerFixture) -> None:
        """Test that a tiktoken error is handled gracefully."""
        # Override the autouse mock specifically for this test to raise an exception
        mocker.patch(
            "tiktoken.get_encoding",
            side_effect=Exception("Encoder error"),
        )
        test_file = tmp_path / "file.txt"
        test_file.write_text("hello")

        result = business_rules.tools.file_system.read_text_file(str(test_file), 1, 0)
        assert (
            "error" in result
            and "Failed to initialize token encoder" in result["error"]
        )  # nosec

    def test_read_success_simple(self, tmp_path: Path) -> None:
        """Test a simple successful file read."""
        content = "Line 1\nLine 2\nLine 3"
        test_file = tmp_path / "file.txt"
        test_file.write_text(content)

        result = business_rules.tools.file_system.read_text_file(str(test_file), 1, 0)

        assert "error" not in result  # nosec
        assert result["content"] == content  # nosec
        assert result["total_lines"] == TOTAL_LINES  # nosec
        assert result["lines_read"] == TOTAL_LINES  # nosec
        assert result["token_count"] == len(content)  # nosec
        assert result["is_truncated"] is False  # nosec

    def test_read_with_start_line(self, tmp_path: Path) -> None:
        """Test reading from a specific start line."""
        content = "Line 1\nLine 2\nLine 3"
        test_file = tmp_path / "file.txt"
        test_file.write_text(content)

        result = business_rules.tools.file_system.read_text_file(
            str(test_file), START_LINE, 0
        )

        assert result["content"] == "Line 2\nLine 3"  # nosec
        assert result["total_lines"] == TOTAL_LINES  # nosec
        assert result["lines_read"] == LINES_READ  # nosec
        assert result["read_start_line"] == START_LINE  # nosec
        assert result["is_truncated"] is True  # nosec

    def test_read_with_max_lines(self, tmp_path: Path) -> None:
        """Test that the max_lines parameter is respected."""
        content = "Line 1\nLine 2\nLine 3\nLine 4"
        test_file = tmp_path / "file.txt"
        test_file.write_text(content)

        result = business_rules.tools.file_system.read_text_file(
            str(test_file), 1, MAX_LINES
        )

        assert result["content"] == "Line 1\nLine 2\n"  # nosec
        assert result["lines_read"] == MAX_LINES  # nosec
        assert result["is_truncated"] is True  # nosec
        assert "truncation_reason" in result  # nosec
        assert f"hit max_lines: {MAX_LINES}" in result["truncation_reason"]  # nosec

    def test_read_with_token_limit(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test that reading with a token limit works correctly."""
        monkeypatch.setattr(
            business_rules.tools.file_system, "MAX_TOKEN_LENGTH", MAX_TOKEN_LENGTH
        )
        # Mock tokens = string length.
        # L1 (7) + L2 (7) = 14. L3 (6) would make 20, which is > 15.
        content = "Line 1\nLine 2\nLine 3"
        test_file = tmp_path / "file.txt"
        test_file.write_text(content)

        result = business_rules.tools.file_system.read_text_file(str(test_file), 1, 0)

        assert result["content"] == "Line 1\nLine 2\n"  # nosec
        assert result["lines_read"] == LINES_READ  # nosec
        assert result["token_count"] == TOKEN_COUNT  # nosec
        assert result["is_truncated"] is True  # nosec
        assert "truncation_reason" in result  # nosec
        assert (
            f"hit MAX_TOKEN_LENGTH: {MAX_TOKEN_LENGTH}" in result["truncation_reason"]
        )  # nosec

    def test_read_with_line_encoding_error(
        self, tmp_path: Path, mock_encoder: MagicMock
    ) -> None:
        """Test that a line encoding error is handled gracefully."""

        def encode_side_effect(s: str) -> list[int]:
            if "BADLINE" in s:
                raise Exception("Token encoding error")
            return [0] * len(s)

        mock_encoder.encode.side_effect = encode_side_effect
        content = "Line 1\nBADLINE 2\nLine 3"
        test_file = tmp_path / "file.txt"
        test_file.write_text(content)

        result = business_rules.tools.file_system.read_text_file(str(test_file), 1, 0)

        assert result["content"] == "Line 1\nLine 3"  # nosec
        assert result["lines_read"] == LINES_READ  # nosec
        assert result["is_truncated"] is True  # nosec


@pytest.mark.usefixtures("mock_settings")
class TestSearchFiles:
    """Tests for the search_files function."""

    @pytest.fixture
    def test_fs(self, tmp_path: Path) -> Path:
        """Create a test file system structure."""
        (tmp_path / "a.txt").write_text("a text")
        (tmp_path / "b.log").write_text("b log")
        (tmp_path / "subdir").mkdir()
        (tmp_path / "subdir" / "c.txt").write_text("c text")
        (tmp_path / "subdir" / "d.md").write_text("d markdown")
        return tmp_path

    def test_search_disallowed(self, disallowed_path: Path) -> None:
        """Test that searching in a disallowed path is not permitted."""
        result = business_rules.tools.file_system.search_files(
            str(disallowed_path), r".*"
        )
        assert isinstance(result, list)  # nosec
        assert len(result) == 1  # nosec
        assert "error" in result[0] and "Access denied" in result[0]["error"]  # nosec

    def test_search_txt_files(self, test_fs: Path) -> None:
        """Test searching for files with a specific extension."""
        result = business_rules.tools.file_system.search_files(
            str(test_fs), r".*\.txt$"
        )
        expected_file_count = 2
        assert len(result) == expected_file_count  # nosec
        paths = {item["path"] for item in result}
        assert str(test_fs / "a.txt") in paths  # nosec
        assert str(test_fs / "subdir" / "c.txt") in paths  # nosec

    def test_search_no_matches(self, test_fs: Path) -> None:
        """Test that an empty list is returned when no files match the search."""
        result = business_rules.tools.file_system.search_files(
            str(test_fs), r".*\.zip$"
        )
        assert result == []  # nosec


@pytest.mark.usefixtures("mock_settings")
class TestReadMediaFile:
    """Tests for read_media_file."""

    def test_read_media_disallowed(self, disallowed_path: Path) -> None:
        """Test that reading media from a disallowed path is not permitted."""
        result = business_rules.tools.file_system.read_media_file(
            str(disallowed_path / "img.png")
        )
        assert "error" in result and "Access denied" in result["error"]  # nosec

    def test_read_media_success(self, tmp_path: Path) -> None:
        """Test a successful media file read."""
        content = b"\x89PNG\r\n\x1a\n"
        test_file = tmp_path / "image.png"
        test_file.write_bytes(content)

        result = business_rules.tools.file_system.read_media_file(str(test_file))

        expected_b64 = base64.b64encode(content).decode("utf-8")
        assert "error" not in result  # nosec
        assert result["content"] == expected_b64  # nosec
        assert result["mime_type"] == "image/png"  # nosec


@pytest.mark.usefixtures("mock_settings")
class TestWriteFile:
    """Tests for write_file."""

    def test_write_disallowed(self, disallowed_path: Path) -> None:
        """Test that writing to a disallowed path is not permitted."""
        result = business_rules.tools.file_system.write_file(
            str(disallowed_path / "file.txt"), "content"
        )
        assert "error" in result and "Access denied" in result["error"]  # nosec

    def test_write_success_new_file(self, tmp_path: Path) -> None:
        """Test successfully writing to a new file."""
        test_file = tmp_path / "new_file.txt"
        content = "Hello, world!"
        result = business_rules.tools.file_system.write_file(str(test_file), content)

        assert result.get("success") is True  # nosec
        assert test_file.read_text() == content  # nosec

    def test_write_creates_directories(self, tmp_path: Path) -> None:
        """Test that write_file creates parent directories as needed."""
        test_file = tmp_path / "new" / "nested" / "dir" / "file.txt"
        result = business_rules.tools.file_system.write_file(str(test_file), "content")
        assert result.get("success") is True  # nosec
        assert test_file.exists()  # nosec

    def test_write_permission_error(
        self, tmp_path: Path, mocker: MockerFixture
    ) -> None:
        """Test that a permission error is handled gracefully."""
        mocker.patch(
            "builtins.open",
            side_effect=OSError("Permission denied"),
        )
        test_file = tmp_path / "protected.txt"
        result = business_rules.tools.file_system.write_file(str(test_file), "content")

        assert "error" in result  # nosec
        assert "Permission denied" in result["error"]  # nosec


@pytest.mark.usefixtures("mock_settings")
class TestEditFile:
    """Tests for edit_file."""

    def test_edit_success_one_match(self, tmp_path: Path) -> None:
        """Test a simple successful edit operation."""
        test_file = tmp_path / "edit.txt"
        test_file.write_text("Hello world")
        result = business_rules.tools.file_system.edit_file(
            str(test_file), "world", "pytest"
        )
        assert result.get("success") is True  # nosec
        assert test_file.read_text() == "Hello pytest"  # nosec


@pytest.mark.usefixtures("mock_settings")
class TestGetFileInfo:
    """Tests for get_file_info."""

    def test_info_file(self, tmp_path: Path) -> None:
        """Test getting information for a single file."""
        test_file = tmp_path / "file.txt"
        file_content = "hello"
        test_file.write_text(file_content)
        result = business_rules.tools.file_system.get_file_info(str(test_file))

        assert "error" not in result  # nosec
        assert result["size"] == len(file_content)  # nosec
        assert result["is_dir"] is False  # nosec


@pytest.mark.usefixtures("mock_settings")
class TestMoveFile:
    """Tests for move_file."""

    def test_move_file_success(self, tmp_path: Path) -> None:
        """Test a successful file move operation."""
        src_file = tmp_path / "source.txt"
        src_file.write_text("content")
        dest_file = tmp_path / "destination.txt"

        result = business_rules.tools.file_system.move_file(
            str(src_file), str(dest_file)
        )
        assert result.get("success") is True  # nosec
        assert not src_file.exists()  # nosec
        assert dest_file.exists()  # nosec


@pytest.mark.usefixtures("mock_settings")
class TestCreateDirectory:
    """Tests for create_directory."""

    def test_create_success(self, tmp_path: Path) -> None:
        """Test a successful directory creation."""
        new_dir = tmp_path / "new_dir"
        result = business_rules.tools.file_system.create_directory(str(new_dir))
        assert result.get("success") is True  # nosec
        assert new_dir.is_dir()  # nosec


@pytest.mark.usefixtures("mock_settings")
class TestListDirectory:
    """Tests for list_directory_with_sizes."""

    def test_list_mixed_content(self, tmp_path: Path) -> None:
        """Test listing a directory with mixed content (files and subdirectories)."""
        test_file = tmp_path / "file.txt"
        test_file.write_text("hello")
        (tmp_path / "subdir").mkdir()

        result = business_rules.tools.file_system.list_directory_with_sizes(
            str(tmp_path)
        )

        assert "error" not in result  # nosec
        items = result.get("items", [])
        expected_item_count = 2
        assert len(items) == expected_item_count  # nosec


@pytest.mark.usefixtures("mock_settings")
class TestDirectoryTree:
    """Tests for directory_tree."""

    def test_tree_dir_not_found(self, tmp_path: Path) -> None:
        """Test that a Directory not found error is handled gracefully."""
        result = business_rules.tools.file_system.directory_tree(
            str(tmp_path / "nonexistent")
        )
        assert "error" in result and "Directory not found" in result["error"]  # nosec

    def test_tree_command_not_found_falls_back_to_python(
        self, mocker: MockerFixture, tmp_path: Path
    ) -> None:
        """When the `tree` binary is unavailable, fall back to a pure-Python tree."""
        from src.utils.routed_command import RoutedCommandResult

        mocker.patch(
            "src.tools.file_system_common.run_routed_command",
            return_value=RoutedCommandResult(
                stdout="Command not found: tree", stderr="", returncode=127
            ),
        )
        (tmp_path / "file.txt").write_text("hello")

        result = business_rules.tools.file_system.directory_tree(str(tmp_path))

        assert "error" not in result  # nosec
        assert "file.txt" in result["tree"]  # nosec
        assert "1 file" in result["tree"]  # nosec

    def test_tree_command_failed_mocked(
        self, mocker: MockerFixture, tmp_path: Path
    ) -> None:
        """Test that a non-zero tree exit code is handled gracefully."""
        from src.utils.routed_command import RoutedCommandResult

        mocker.patch(
            "src.tools.file_system_common.run_routed_command",
            return_value=RoutedCommandResult(
                stdout="", stderr="Mocked stderr error", returncode=1
            ),
        )

        result = business_rules.tools.file_system.directory_tree(str(tmp_path))
        assert "error" in result and "Mocked stderr error" in result["error"]  # nosec

    def test_tree_success_simple(self, mocker: MockerFixture, tmp_path: Path) -> None:
        """Test a simple successful directory tree generation."""
        from src.utils.routed_command import RoutedCommandResult

        expected_output = f"{tmp_path}\n└── file.txt\n\n0 directories, 1 file"

        mock_run = mocker.patch(
            "src.tools.file_system_common.run_routed_command",
            return_value=RoutedCommandResult(
                stdout=expected_output, stderr="", returncode=0
            ),
        )

        result = business_rules.tools.file_system.directory_tree(str(tmp_path))

        assert "error" not in result  # nosec
        assert result["tree"] == expected_output  # nosec
        mock_run.assert_called_once()

    def test_tree_success_with_options(
        self, mocker: MockerFixture, tmp_path: Path
    ) -> None:
        """Test that directory tree generation with options works correctly."""
        from src.utils.routed_command import RoutedCommandResult

        mock_run = mocker.patch(
            "src.tools.file_system_common.run_routed_command",
            return_value=RoutedCommandResult(stdout="...", stderr="", returncode=0),
        )

        result = business_rules.tools.file_system.directory_tree(
            str(tmp_path), max_depth=MAX_LINES, show_hidden=True
        )

        assert "error" not in result  # nosec
        assert result["max_depth"] == MAX_LINES  # nosec
        assert result["show_hidden"] is True  # nosec
        mock_run.assert_called_once()
