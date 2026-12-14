"""Tests for strict review filesystem tools on executor workspaces."""

import pytest

from src.tools import file_system_common as fsc
from src.tools import file_system_review_strict as fs
from src.utils.session_workspace import (
    bind_session_workspace,
    current_session_workspace,
    release_session_workspace,
)
from tests.conftest import restore_attrs, wrap_async_attrs


@pytest.fixture(autouse=True)
def _drive_fs_tools():
    originals = wrap_async_attrs(fs, "read_text_file", "get_file_info")
    yield
    restore_attrs(fs, originals)


def test_read_text_file_reads_executor_workspace_content(monkeypatch) -> None:
    bind_session_workspace("test-session")
    try:
        ws_root = current_session_workspace()
        path = f"{ws_root}/pr_177_abcd/repo/src/file.py"

        def _fake_file_op(endpoint: str, payload: dict) -> dict:
            if endpoint == "read":
                assert payload == {"session_name": "test-session", "path": path}  # nosec
                return {"content": "print('hello')\n"}
            if endpoint == "list":
                assert payload == {  # nosec
                    "session_name": "test-session",
                    "path": f"{ws_root}/pr_177_abcd/repo/src",
                }
                return {
                    "items": [
                        {
                            "name": "file.py",
                            "path": path,
                            "size": 15,
                            "is_dir": False,
                        }
                    ]
                }
            raise AssertionError(f"unexpected endpoint: {endpoint}")

        monkeypatch.setattr(fsc, "_executor_file_op", _fake_file_op)

        result = fs.read_text_file(path, start_line=1, max_lines=10)

        assert "error" not in result  # nosec
        assert result["content"] == "print('hello')\n"  # nosec
        assert result["size"] == 15  # nosec
        assert result["total_lines"] == 1  # nosec
    finally:
        release_session_workspace()


def test_get_file_info_uses_executor_metadata(monkeypatch) -> None:
    bind_session_workspace("test-session")
    try:
        ws_root = current_session_workspace()
        path = f"{ws_root}/pr_177_abcd/repo/src/file.py"

        monkeypatch.setattr(
            fsc,
            "_executor_file_op",
            lambda endpoint, payload: {
                "items": [
                    {"name": "file.py", "path": path, "size": 15, "is_dir": False}
                ]
            },
        )

        result = fs.get_file_info(path)

        assert result == {  # nosec
            "path": path,
            "name": "file.py",
            "size": 15,
            "is_dir": False,
        }
    finally:
        release_session_workspace()


def test_read_text_file_not_found_includes_directory_hint(monkeypatch) -> None:
    """The strict variant must surface the shared recovery hint, not str(exc)."""
    bind_session_workspace("test-session")
    try:
        ws_root = current_session_workspace()
        repo = f"{ws_root}/pr_177_abcd/repo"
        path = f"{repo}/src/app/not-found.tsx"

        def _fake_file_op(endpoint: str, payload: dict) -> dict:
            if endpoint == "read":
                return {"error": f"File not found: {path}"}
            if endpoint == "list":
                if payload["path"] == repo:
                    return {
                        "items": [
                            {
                                "name": "app",
                                "path": f"{repo}/app",
                                "size": 0,
                                "is_dir": True,
                            }
                        ]
                    }
                return {"error": f"Directory not found: {payload['path']}"}
            raise AssertionError(f"unexpected endpoint: {endpoint}")

        monkeypatch.setattr(fsc, "_executor_file_op", _fake_file_op)

        result = fs.read_text_file(path, start_line=1, max_lines=10)

        assert result["error"].startswith(f"File not found: {path}")  # nosec
        assert f"Nearest existing directory is '{repo}'" in result["error"]  # nosec
        assert "app/" in result["error"]  # nosec
        assert "list_files or search_files" in result["error"]  # nosec
    finally:
        release_session_workspace()
