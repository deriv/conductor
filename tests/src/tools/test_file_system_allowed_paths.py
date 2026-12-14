"""Tests for allowed-path filesystem tools on executor workspaces."""

from unittest.mock import MagicMock

import pytest
from pytest_mock import MockerFixture

from src.tools import file_system_allowed_paths as fs
from src.tools import file_system_common as fsc
from src.utils.session_workspace import (
    bind_session_workspace,
    current_session_workspace,
    release_session_workspace,
)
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
    originals = wrap_async_attrs(fs, *_FS_TOOLS)
    yield
    restore_attrs(fs, originals)


@pytest.fixture(autouse=True)
def grant_write_access(mocker: MockerFixture) -> MagicMock:
    """Grant write-level access so @require_access-guarded tools run in tests."""
    return mocker.patch("src.tools.authz._get_access_level", return_value="write")


def test_read_text_file_reads_executor_workspace_content(monkeypatch) -> None:
    bind_session_workspace("issue-session")
    try:
        ws_root = current_session_workspace()
        path = f"{ws_root}/github_tools_abcd/repo/docker-compose.yml"

        def _fake_file_op(endpoint: str, payload: dict) -> dict:
            if endpoint == "read":
                assert payload == {"session_name": "issue-session", "path": path}  # nosec
                return {"content": "services:\n  api:\n"}
            if endpoint == "list":
                assert payload == {  # nosec
                    "session_name": "issue-session",
                    "path": f"{ws_root}/github_tools_abcd/repo",
                }
                return {
                    "items": [
                        {
                            "name": "docker-compose.yml",
                            "path": path,
                            "size": 17,
                            "is_dir": False,
                        }
                    ]
                }
            raise AssertionError(f"unexpected endpoint: {endpoint}")

        monkeypatch.setattr(fsc, "_executor_file_op", _fake_file_op)

        result = fs.read_text_file(path, start_line=1, max_lines=20)

        assert "error" not in result  # nosec
        assert result["content"] == "services:\n  api:\n"  # nosec
        assert result["size"] == 17  # nosec
    finally:
        release_session_workspace()


def test_get_file_info_uses_executor_workspace_metadata(monkeypatch) -> None:
    bind_session_workspace("issue-session")
    try:
        ws_root = current_session_workspace()
        path = f"{ws_root}/github_tools_abcd/repo/deploy.sh"

        monkeypatch.setattr(
            fsc,
            "_executor_file_op",
            lambda endpoint, payload: {
                "items": [
                    {"name": "deploy.sh", "path": path, "size": 42, "is_dir": False}
                ]
            },
        )

        result = fs.get_file_info(path)

        assert result == {  # nosec
            "path": path,
            "name": "deploy.sh",
            "size": 42,
            "is_dir": False,
        }
    finally:
        release_session_workspace()


def test_write_file_sensitive_env_path_returns_clear_error(monkeypatch, caplog) -> None:
    bind_session_workspace("issue-session")
    try:
        ws_root = current_session_workspace()
        path = f"{ws_root}/github_tools_abcd/repo/playwright/.env.staging"

        result = fs.write_file(path, "TEST_ENV=staging\n")

        assert "error" in result  # nosec
        assert "credential and env files" in result["error"]  # nosec
        assert "outside of allowed directories" not in result["error"]  # nosec
        assert "credential and env files" in caplog.text  # nosec
        assert "Allowed: /tmp" not in caplog.text  # nosec
    finally:
        release_session_workspace()


def test_read_text_file_not_found_lists_nearest_existing_directory(monkeypatch) -> None:
    """A guessed path must get a recovery hint, not a dead-end error.

    Regression: the agent hallucinated <clone>/src/app/not-found.tsx (a
    Next.js convention file the repo did not have) and the bare
    "File not found" response gave it nothing to self-correct with
    (prod: executor_file_read_failed on example-web-app).
    """
    bind_session_workspace("issue-session")
    try:
        ws_root = current_session_workspace()
        repo = f"{ws_root}/github_tools_abcd/example-web-app"
        path = f"{repo}/src/app/not-found.tsx"

        def _fake_file_op(endpoint: str, payload: dict) -> dict:
            if endpoint == "read":
                return {"error": f"File not found: {path}"}
            if endpoint == "list":
                target = payload["path"]
                if target in {f"{repo}/src/app", f"{repo}/src"}:
                    return {"error": f"Directory not found: {target}"}
                assert target == repo  # nosec
                return {
                    "items": [
                        {
                            "name": "app",
                            "path": f"{repo}/app",
                            "size": 0,
                            "is_dir": True,
                        },
                        {
                            "name": "package.json",
                            "path": f"{repo}/package.json",
                            "size": 512,
                            "is_dir": False,
                        },
                    ]
                }
            raise AssertionError(f"unexpected endpoint: {endpoint}")

        monkeypatch.setattr(fsc, "_executor_file_op", _fake_file_op)

        result = fs.read_text_file(path, start_line=1, max_lines=20)

        error = result["error"]
        assert error.startswith(f"File not found: {path}")  # nosec
        assert f"Nearest existing directory is '{repo}'" in error  # nosec
        assert "app/" in error  # nosec
        assert "package.json" in error  # nosec
        assert "list_files or search_files" in error  # nosec
    finally:
        release_session_workspace()


def test_read_text_file_not_found_falls_back_to_plain_message(monkeypatch) -> None:
    """If no ancestor can be listed, the plain not-found message is returned."""
    bind_session_workspace("issue-session")
    try:
        ws_root = current_session_workspace()
        path = f"{ws_root}/github_tools_abcd/repo/missing.ts"

        monkeypatch.setattr(
            fsc,
            "_executor_file_op",
            lambda endpoint, payload: {"error": f"not found: {payload['path']}"},
        )

        result = fs.read_text_file(path, start_line=1, max_lines=20)

        assert result["error"] == f"File not found: {path}"  # nosec
    finally:
        release_session_workspace()
