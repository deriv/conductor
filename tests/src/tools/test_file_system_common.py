"""Tests for shared file-system helper functions."""

import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from src.tools import file_system_common  # noqa: E402
from src.tools.file_system_common import (  # noqa: E402
    create_directory,
    delete_file,
    directory_tree,
    edit_file,
    file_not_found_message,
    is_git_directory,
    is_path_within_allowed_dirs,
    list_directory_with_sizes,
    move_file,
    read_file_content,
    search_files,
    write_file,
)
from src.utils import session_workspace  # noqa: E402
from tests.conftest import drive_async

create_directory = drive_async(create_directory)
delete_file = drive_async(delete_file)
directory_tree = drive_async(directory_tree)
edit_file = drive_async(edit_file)
file_not_found_message = drive_async(file_not_found_message)
list_directory_with_sizes = drive_async(list_directory_with_sizes)
move_file = drive_async(move_file)
read_file_content = drive_async(read_file_content)
search_files = drive_async(search_files)
write_file = drive_async(write_file)


def test_is_path_within_allowed_dirs_allows_descendants(tmp_path: Path) -> None:
    """Allowed directories should include nested descendants."""
    target = tmp_path / "nested" / "file.txt"

    assert is_path_within_allowed_dirs(  # nosec
        str(target),
        [str(tmp_path)],
        allow_system_temp=False,
    )


def test_is_path_within_allowed_dirs_rejects_outside_path(tmp_path: Path) -> None:
    """Paths outside the allowlist should be rejected."""
    outside = tmp_path.parent / "outside.txt"

    assert not is_path_within_allowed_dirs(  # nosec
        str(outside),
        [str(tmp_path)],
        allow_system_temp=False,
    )


def test_is_git_directory_flags_nested_git_paths() -> None:
    """Any nested .git segment should be blocked."""
    logger = MagicMock()

    result = is_git_directory("/repo/.git/config", logger)

    assert result is True  # nosec
    logger.error.assert_called_once()


def test_read_file_content_enforces_token_limit(tmp_path: Path) -> None:
    """Shared reader should truncate once the token budget is exceeded."""
    file_path = tmp_path / "example.txt"
    file_path.write_text("Line 1\nLine 2\nLine 3")

    encoder = MagicMock()
    encoder.encode.side_effect = lambda s: [0] * len(s)
    logger = MagicMock()

    content_lines, total_lines, lines_read, token_count, hit_max, hit_token = (
        read_file_content(
            str(file_path),
            0,
            False,
            0,
            encoder,
            max_token_length=15,
            logger=logger,
        )
    )

    assert content_lines == ["Line 1\n", "Line 2\n"]  # nosec
    assert total_lines == 3  # nosec
    assert lines_read == 2  # nosec
    assert token_count == 14  # nosec
    assert hit_max is False  # nosec
    assert hit_token is True  # nosec


def test_search_files_returns_matches(tmp_path: Path) -> None:
    """Shared search should match filenames recursively."""
    (tmp_path / "a.txt").write_text("a")
    (tmp_path / "subdir").mkdir()
    (tmp_path / "subdir" / "b.txt").write_text("b")

    results = search_files(
        str(tmp_path),
        r".*\.txt$",
        is_path_allowed=lambda path: True,
        logger=MagicMock(),
    )

    paths = {item["path"] for item in results}
    assert len(results) == 2  # nosec
    assert str(tmp_path / "a.txt") in paths  # nosec
    assert str(tmp_path / "subdir" / "b.txt") in paths  # nosec


def test_list_directory_with_sizes_returns_items(tmp_path: Path) -> None:
    """Shared directory listing should include files and directories."""
    file_path = tmp_path / "file.txt"
    file_path.write_text("hello")
    (tmp_path / "subdir").mkdir()

    result = list_directory_with_sizes(
        str(tmp_path),
        is_path_allowed=lambda path: True,
    )

    assert "error" not in result  # nosec
    assert len(result["items"]) == 2  # nosec


def test_directory_tree_rejects_disallowed_path(tmp_path: Path) -> None:
    """Shared tree helper should deny paths outside the allowlist."""
    result = directory_tree(
        str(tmp_path),
        is_path_allowed=lambda path: False,
        logger=MagicMock(),
    )

    assert "error" in result  # nosec
    assert "Access denied" in result["error"]  # nosec


def test_write_file_writes_content(tmp_path: Path) -> None:
    """Shared writer should create parent directories and write content."""
    file_path = tmp_path / "nested" / "file.txt"

    result = write_file(
        str(file_path),
        "hello",
        is_path_allowed=lambda path: True,
        is_git_directory=lambda path: False,
        beautify_content=lambda content: content,
    )

    assert result["success"] is True  # nosec
    assert file_path.read_text() == "hello"  # nosec


def test_edit_file_replaces_content(tmp_path: Path) -> None:
    """Shared editor should replace content in-place."""
    file_path = tmp_path / "edit.txt"
    file_path.write_text("hello world")

    result = edit_file(
        str(file_path),
        "world",
        "pytest",
        is_path_allowed=lambda path: True,
        is_git_directory=lambda path: False,
        beautify_content=lambda content: content,
    )

    assert result["success"] is True  # nosec
    assert file_path.read_text() == "hello pytest"  # nosec


def test_delete_file_rejects_directories(tmp_path: Path) -> None:
    """Shared delete should reject directory paths."""
    result = delete_file(
        str(tmp_path),
        is_path_allowed=lambda path: True,
        is_git_directory=lambda path: False,
    )

    assert "error" in result  # nosec
    assert result["error"]  # nosec


def test_move_file_moves_path(tmp_path: Path) -> None:
    """Shared move should relocate the source path."""
    source = tmp_path / "source.txt"
    destination = tmp_path / "destination.txt"
    source.write_text("content")

    result = move_file(
        str(source),
        str(destination),
        is_path_allowed=lambda path: True,
        is_git_directory=lambda path: False,
    )

    assert result["success"] is True  # nosec
    assert not source.exists()  # nosec
    assert destination.exists()  # nosec


def test_create_directory_creates_nested_path(tmp_path: Path) -> None:
    """Shared create_directory should create nested directories."""
    directory_path = tmp_path / "nested" / "path"

    result = create_directory(
        str(directory_path),
        is_path_allowed=lambda path: True,
    )

    assert result["success"] is True  # nosec
    assert directory_path.is_dir()  # nosec


def test_read_file_content_local_binary_raises_value_error(tmp_path: Path) -> None:
    """Binary files must not surface as a raw UnicodeDecodeError."""
    png_path = tmp_path / "test-failed-1.png"
    png_path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16)

    with pytest.raises(ValueError, match="not valid UTF-8"):
        read_file_content(
            str(png_path),
            0,
            False,
            0,
            MagicMock(),
            max_token_length=100,
            logger=MagicMock(),
        )


def test_read_file_content_executor_binary_raises_value_error(
    tmp_path: Path, monkeypatch
) -> None:
    """Executor-side binary reads raise ValueError, not FileNotFoundError.

    Regression: a Playwright PNG screenshot read via read_text_file logged
    executor_file_read_failed and reported the file as missing.
    """
    monkeypatch.setattr(
        session_workspace.settings, "CODE_EXECUTOR_WORKSPACE_PATH", str(tmp_path)
    )
    workspace = session_workspace.bind_session_workspace("sess1")
    png_path = f"{workspace}/test-results/test-failed-1.png"

    def fake_executor_op(endpoint: str, payload: dict) -> dict:
        assert endpoint == "read"  # nosec
        assert payload["path"] == png_path  # nosec
        return {
            "error": (
                f"File is not valid UTF-8 text (likely binary): {png_path}. "
                "Use the binary/media file read tool instead of read_text_file."
            )
        }

    monkeypatch.setattr(file_system_common, "_executor_file_op", fake_executor_op)
    logger = MagicMock()

    try:
        with pytest.raises(ValueError, match="not valid UTF-8"):
            read_file_content(
                png_path, 0, False, 0, MagicMock(), max_token_length=100, logger=logger
            )
    finally:
        session_workspace.release_session_workspace()

    logger.error.assert_not_called()


def test_read_file_content_executor_missing_raises_file_not_found(
    tmp_path: Path, monkeypatch
) -> None:
    """Executor-side missing files still raise FileNotFoundError."""
    monkeypatch.setattr(
        session_workspace.settings, "CODE_EXECUTOR_WORKSPACE_PATH", str(tmp_path)
    )
    workspace = session_workspace.bind_session_workspace("sess1")
    missing_path = f"{workspace}/gone.txt"

    def fake_executor_op(endpoint: str, payload: dict) -> dict:
        return {"error": f"File not found: {payload['path']}"}

    monkeypatch.setattr(file_system_common, "_executor_file_op", fake_executor_op)

    try:
        with pytest.raises(FileNotFoundError, match="File not found"):
            read_file_content(
                missing_path,
                0,
                False,
                0,
                MagicMock(),
                max_token_length=100,
                logger=MagicMock(),
            )
    finally:
        session_workspace.release_session_workspace()


def test_file_not_found_message_lists_nearest_existing_directory(
    tmp_path: Path,
) -> None:
    """The hint walks past missing ancestors to the nearest real directory.

    Regression: the agent guessed <clone>/src/app/not-found.tsx in a repo
    whose layout was app/ (no src/, no custom not-found page); the bare
    error gave it nothing to self-correct with.
    """
    repo = tmp_path / "repo"
    (repo / "app").mkdir(parents=True)
    (repo / "package.json").write_text("{}", encoding="utf-8")
    missing = repo / "src" / "app" / "not-found.tsx"

    message = file_not_found_message(str(missing))

    assert message.startswith(f"File not found: {missing}")  # nosec
    assert f"Nearest existing directory is '{repo}'" in message  # nosec
    assert "app/" in message  # nosec
    assert "package.json" in message  # nosec
    assert "list_files or search_files" in message  # nosec


def test_file_not_found_message_falls_back_to_plain_message(tmp_path: Path) -> None:
    """When no ancestor can be listed within the walk limit, stay plain."""
    missing = tmp_path / "a" / "b" / "c" / "d" / "e" / "f" / "missing.ts"

    message = file_not_found_message(str(missing))

    assert message == f"File not found: {missing}"  # nosec


def test_read_file_bytes_resolves_browser_media_url_locally(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Screenshot URLs must not be remapped onto the executor."""
    media = tmp_path / "browser-media"
    shot = media / "browser" / "x.png"
    shot.parent.mkdir(parents=True)
    shot.write_bytes(b"PNG-BYTES")
    monkeypatch.setattr(
        "src.utils.ephemeral_tooling_paths.settings.BROWSER_MEDIA_PATH", str(media)
    )
    monkeypatch.setattr(
        session_workspace.settings, "CODE_EXECUTOR_WORKSPACE_PATH", str(tmp_path / "ws")
    )
    session_workspace.bind_session_workspace("s1")

    def _fail_executor(*_args, **_kwargs):  # noqa: ANN002
        raise AssertionError("executor must not be called for browser-media")

    monkeypatch.setattr(file_system_common, "_file_op", _fail_executor)
    try:
        assert (  # nosec
            file_system_common.read_file_bytes("/browser-media/browser/x.png")
            == b"PNG-BYTES"
        )
        assert (  # nosec
            file_system_common.read_file_bytes(
                "FILE:/browser-media/browser/x.png?exp=1&sig=abc"
            )
            == b"PNG-BYTES"
        )
        assert is_path_within_allowed_dirs(  # nosec
            "/browser-media/browser/x.png",
            [],
            allow_system_temp=False,
        )
        media_result = file_system_common.read_media_file(
            "FILE:/browser-media/browser/x.png?exp=1&sig=abc",
            is_path_allowed=lambda path: True,
        )
        assert "error" not in media_result  # nosec
        assert media_result["name"] == "x.png"  # nosec
        assert media_result["size"] == 9  # nosec
        info = file_system_common.get_file_info(
            "/browser-media/browser/x.png?exp=1&sig=abc",
            is_path_allowed=lambda path: True,
        )
        assert "error" not in info  # nosec
        assert info["size"] == 9  # nosec
        listed = list_directory_with_sizes(
            "/browser-media/browser?exp=1&sig=abc",
            is_path_allowed=lambda path: True,
        )
        assert "error" not in listed  # nosec
        names = {item["name"] for item in listed["items"]}
        assert "x.png" in names  # nosec
        searched = search_files(
            "/browser-media/browser",
            r".*\.png$",
            is_path_allowed=lambda path: True,
            logger=MagicMock(),
        )
        assert any(item.get("name") == "x.png" for item in searched)  # nosec
        tree = directory_tree(
            "/browser-media/browser",
            is_path_allowed=lambda path: True,
            logger=MagicMock(),
        )
        assert "error" not in tree  # nosec
        assert "x.png" in tree["tree"]  # nosec
    finally:
        session_workspace.release_session_workspace()


def test_write_and_edit_unwrap_file_prefix(tmp_path: Path) -> None:
    """FILE: must not be treated as a literal directory name."""
    target = tmp_path / "note.txt"
    written = write_file(
        f"FILE:{target}",
        "hello",
        is_path_allowed=lambda path: True,
        is_git_directory=lambda path: False,
        beautify_content=lambda content: content,
    )
    assert written["success"] is True  # nosec
    assert target.read_text() == "hello"  # nosec
    assert not Path("FILE:").exists()  # nosec

    edited = edit_file(
        f"FILE:{target}",
        "hello",
        "world",
        is_path_allowed=lambda path: True,
        is_git_directory=lambda path: False,
        beautify_content=lambda content: content,
    )
    assert edited["success"] is True  # nosec
    assert target.read_text() == "world"  # nosec

    deleted = delete_file(
        f"FILE:{target}",
        is_path_allowed=lambda path: True,
        is_git_directory=lambda path: False,
    )
    assert deleted["success"] is True  # nosec
    assert not target.exists()  # nosec
