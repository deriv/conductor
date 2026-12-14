"""Self-check for the per-session executor: path scoping, HTTP executor calls."""

import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from src.tools import command_line_allowed_paths as clt
from src.tools import file_system_common as fsc
from src.utils import command_line_allowed_paths as clu
from src.utils import session_workspace as sw
from tests.conftest import restore_attrs, wrap_async_attrs


@pytest.fixture(autouse=True)
def _drive_async_helpers():
    cmd = wrap_async_attrs(clt, "run_command")
    fs = wrap_async_attrs(fsc, "write_file", "read_file_content")
    yield
    restore_attrs(clt, cmd)
    restore_attrs(fsc, fs)


_BOUND_CLIENT = MagicMock()


def _bind_async_client(mock_response: MagicMock):
    """Patch target for ``_get_sync_client`` that records the last mock client."""
    global _BOUND_CLIENT
    client = MagicMock()
    client.post = MagicMock(return_value=mock_response)
    client.is_closed = False
    _BOUND_CLIENT = client

    def _get() -> MagicMock:
        return client

    return _get


def test_validate_path_confined_to_session_workspace(tmp_path) -> None:
    """When a workspace is bound, only paths inside it validate."""
    ws = tmp_path / "exec" / "sessA"
    ws.mkdir(parents=True)
    # Non-temp path: temp→workspace remapping must not mask cross-session isolation.
    sibling_outside = "/app/exec/sessB/secret.txt"

    token = sw._session_ctx.set(("sessA", str(ws)))
    try:
        assert clu.validate_path(str(ws / "repo" / "file.txt")) is True  # nosec
        assert clu.validate_path(sibling_outside) is False  # nosec
        # Broad /app access is denied while a workspace is bound.
        assert clu.validate_path("/app/other.txt") is False  # nosec
    finally:
        sw._session_ctx.reset(token)

    # Unscoped behavior is unchanged: system temp is allowed again.
    assert clu.validate_path("/tmp/other.txt") is True  # nosec


def test_bind_session_workspace_if_unbound_is_idempotent(tmp_path) -> None:
    """Second bind is a no-op when a workspace is already bound."""
    with patch.object(sw.settings, "CODE_EXECUTOR_WORKSPACE_PATH", str(tmp_path)):
        sw.release_session_workspace()
        first = sw.bind_session_workspace_if_unbound("sess-a")
        assert first is not None  # nosec
        assert sw.current_session_name() == "sess-a"  # nosec
        second = sw.bind_session_workspace_if_unbound("sess-b")
        assert second is None  # nosec
        assert sw.current_session_name() == "sess-a"  # nosec
        sw.release_session_workspace()


def test_bind_session_workspace_sets_contextvar_only(tmp_path) -> None:
    """With an executor URL configured, bind sets ContextVar but creates no local dir."""
    with (
        patch.object(sw.settings, "CODE_EXECUTOR_WORKSPACE_PATH", str(tmp_path)),
        patch.object(sw.settings, "CODE_EXECUTOR_URL", "http://code-executor:8001"),
    ):
        root = sw.bind_session_workspace("my-session")
        try:
            assert sw.current_session_name() == "my-session"  # nosec
            assert sw.current_session_workspace() == root  # nosec
            assert not os.path.exists(root), "No local directory should be created"  # nosec
        finally:
            sw.release_session_workspace()

    assert sw.current_session_name() is None  # nosec


def test_bind_session_workspace_creates_local_dir_without_executor(tmp_path) -> None:
    """Empty CODE_EXECUTOR_URL creates the session dir on the host."""
    with (
        patch.object(sw.settings, "CODE_EXECUTOR_WORKSPACE_PATH", str(tmp_path)),
        patch.object(sw.settings, "CODE_EXECUTOR_URL", ""),
    ):
        root = sw.bind_session_workspace("ci-session")
        try:
            assert sw.current_session_name() == "ci-session"  # nosec
            assert os.path.isdir(root)  # nosec
        finally:
            sw.release_session_workspace()


def test_bind_session_workspace_skips_mkdir_when_executor_url_set(tmp_path) -> None:
    """Read-only conductor-server root must not block bind when the executor owns /workspace."""
    with (
        patch.object(sw.settings, "CODE_EXECUTOR_WORKSPACE_PATH", "/workspace"),
        patch.object(sw.settings, "CODE_EXECUTOR_URL", "http://code-executor:8001"),
        patch.dict("os.environ", {"CODE_REVIEWER_CI_MODE": "true"}, clear=False),
        patch.object(
            sw.os,
            "makedirs",
            side_effect=OSError(30, "Read-only file system", "/workspace"),
        ) as mkdir,
    ):
        root = sw.bind_session_workspace("1789049386.199069")
        try:
            assert sw.current_session_name() == "1789049386.199069"  # nosec
            assert root == "/workspace/exec/1789049386.199069"  # nosec
            mkdir.assert_not_called()
        finally:
            sw.release_session_workspace()


def test_run_command_routes_through_executor_service(tmp_path) -> None:
    """run_command POSTs to the code-executor service instead of spawning subprocesses."""
    ws = str(tmp_path / "exec" / "sessA")
    os.makedirs(ws)

    mock_response = MagicMock()
    mock_response.json.return_value = {"stdout": "ok", "stderr": "", "exit_code": 0}
    mock_response.raise_for_status.return_value = None

    token = sw._session_ctx.set(("sessA", ws))
    with (
        patch.object(clt.settings, "CODE_EXECUTOR_URL", "http://code-executor:8001"),
        patch.object(clt.settings, "CODE_EXECUTOR_SECRET", "test-secret"),
        patch(
            "src.tools.executor_client._get_sync_client",
            _bind_async_client(mock_response),
        ),
    ):
        try:
            out = clt.run_command(["git", "status"], working_directory=ws)
        finally:
            sw._session_ctx.reset(token)

    assert out == "ok"  # nosec
    _BOUND_CLIENT.post.assert_called_once()
    payload = _BOUND_CLIENT.post.call_args.kwargs["json"]
    assert payload["session_name"] == "sessA"  # nosec
    assert payload["command"] == ["git", "status"]  # nosec


def test_run_command_remaps_testmu_temp_to_session_workspace(tmp_path) -> None:
    """run_command must POST a session-scoped cwd for /tmp/testmu-* projects."""
    ws = str(tmp_path / "exec" / "sessA")
    os.makedirs(ws)

    mock_response = MagicMock()
    mock_response.json.return_value = {"stdout": "ok", "stderr": "", "exit_code": 0}
    mock_response.raise_for_status.return_value = None

    bs_cwd = os.path.join(tempfile.gettempdir(), "testmu-your-app-layout")
    token = sw._session_ctx.set(("sessA", ws))
    with (
        patch.object(clt.settings, "CODE_EXECUTOR_URL", "http://code-executor:8001"),
        patch.object(clt.settings, "CODE_EXECUTOR_SECRET", "test-secret"),
        patch(
            "src.tools.executor_client._get_sync_client",
            _bind_async_client(mock_response),
        ),
    ):
        try:
            out = clt.run_command(["npm", "install"], working_directory=bs_cwd)
        finally:
            sw._session_ctx.reset(token)

    assert out == "ok"  # nosec
    payload = _BOUND_CLIENT.post.call_args.kwargs["json"]
    assert payload["working_directory"] == os.path.join(ws, "testmu-your-app-layout")  # nosec


def test_run_command_allows_testmu_env_vars(tmp_path) -> None:
    """TestMu setup may pass username/access key via TESTMU_* env_vars."""
    ws = str(tmp_path / "exec" / "sessA")
    os.makedirs(ws)

    mock_response = MagicMock()
    mock_response.json.return_value = {"stdout": "ok", "stderr": "", "exit_code": 0}
    mock_response.raise_for_status.return_value = None

    bs_cwd = os.path.join(tempfile.gettempdir(), "testmu-your-app-layout")
    env_vars = {
        "TESTMU_USERNAME": "bs-user",
        "TESTMU_ACCESS_KEY": "bs-key",
    }
    token = sw._session_ctx.set(("sessA", ws))
    with (
        patch.object(clt.settings, "CODE_EXECUTOR_URL", "http://code-executor:8001"),
        patch.object(clt.settings, "CODE_EXECUTOR_SECRET", "test-secret"),
        patch(
            "src.tools.executor_client._get_sync_client",
            _bind_async_client(mock_response),
        ),
    ):
        try:
            out = clt.run_command(
                ["npx", "setup", "--username", "bs-user", "--key", "bs-key"],
                working_directory=bs_cwd,
                env_vars=env_vars,
            )
        finally:
            sw._session_ctx.reset(token)

    assert out == "ok"  # nosec
    payload = _BOUND_CLIENT.post.call_args.kwargs["json"]
    assert payload["env_vars"] == {  # nosec
        "TESTMU_USERNAME": "bs-user",
        "TESTMU_ACCESS_KEY": "bs-key",
    }


def test_run_command_unwraps_bash_cd_npm_install(tmp_path) -> None:
    """``bash -c 'cd /tmp/testmu-* && npm install ...'`` runs on code-executor."""
    ws = str(tmp_path / "exec" / "sessA")
    os.makedirs(ws)

    mock_response = MagicMock()
    mock_response.json.return_value = {
        "stdout": "added packages",
        "stderr": "",
        "exit_code": 0,
    }
    mock_response.raise_for_status.return_value = None

    bs_cwd = os.path.join(tempfile.gettempdir(), "testmu-your-app-layout")
    bash_cmd = [
        "bash",
        "-c",
        f"cd {bs_cwd} && npm install --save-dev hyperexecute@latest "
        "@playwright/test 2>&1 | tail -5",
    ]
    token = sw._session_ctx.set(("sessA", ws))
    with (
        patch.object(clt.settings, "CODE_EXECUTOR_URL", "http://code-executor:8001"),
        patch.object(clt.settings, "CODE_EXECUTOR_SECRET", "test-secret"),
        patch(
            "src.tools.executor_client._get_sync_client",
            _bind_async_client(mock_response),
        ),
    ):
        try:
            out = clt.run_command(bash_cmd)
        finally:
            sw._session_ctx.reset(token)

    assert out == "added packages"  # nosec
    payload = _BOUND_CLIENT.post.call_args.kwargs["json"]
    assert payload["command"] == [
        "npm",
        "install",
        "--save-dev",
        "hyperexecute@latest",
        "@playwright/test",
    ]  # nosec
    assert payload["working_directory"] == os.path.join(ws, "testmu-your-app-layout")  # nosec


def test_run_command_remaps_ls_testmu_path(tmp_path) -> None:
    """``ls /tmp/testmu-*`` must target the session workspace on code-executor."""
    ws = str(tmp_path / "exec" / "sessA")
    os.makedirs(ws)

    mock_response = MagicMock()
    mock_response.json.return_value = {
        "stdout": "package.json\n",
        "stderr": "",
        "exit_code": 0,
    }
    mock_response.raise_for_status.return_value = None

    bs_dir = os.path.join(tempfile.gettempdir(), "testmu-your-app-layout")
    token = sw._session_ctx.set(("sessA", ws))
    with (
        patch.object(clt.settings, "CODE_EXECUTOR_URL", "http://code-executor:8001"),
        patch.object(clt.settings, "CODE_EXECUTOR_SECRET", "test-secret"),
        patch(
            "src.tools.executor_client._get_sync_client",
            _bind_async_client(mock_response),
        ),
    ):
        try:
            out = clt.run_command(["ls", bs_dir])
        finally:
            sw._session_ctx.reset(token)

    assert out == "package.json\n"  # nosec
    payload = _BOUND_CLIENT.post.call_args.kwargs["json"]
    assert payload["command"] == ["ls", os.path.join(ws, "testmu-your-app-layout")]  # nosec


def test_run_command_remaps_find_testmu_path(tmp_path) -> None:
    """``find /tmp/testmu-*`` must target the session workspace on code-executor."""
    ws = str(tmp_path / "exec" / "sessA")
    os.makedirs(ws)

    mock_response = MagicMock()
    mock_response.json.return_value = {
        "stdout": "/workspace/exec/sessA/testmu-your-app-layout/package.json\n",
        "stderr": "",
        "exit_code": 0,
    }
    mock_response.raise_for_status.return_value = None

    token = sw._session_ctx.set(("sessA", ws))
    with (
        patch.object(clt.settings, "CODE_EXECUTOR_URL", "http://code-executor:8001"),
        patch.object(clt.settings, "CODE_EXECUTOR_SECRET", "test-secret"),
        patch(
            "src.tools.executor_client._get_sync_client",
            _bind_async_client(mock_response),
        ),
    ):
        try:
            out = clt.run_command(["find", "/tmp/testmu-your-app-layout", "-type", "f"])
        finally:
            sw._session_ctx.reset(token)

    assert "package.json" in out  # nosec
    payload = _BOUND_CLIENT.post.call_args.kwargs["json"]
    assert payload["command"] == [
        "find",
        os.path.join(ws, "testmu-your-app-layout"),
        "-type",
        "f",
    ]  # nosec


def test_run_command_intercepts_bash_cat_heredoc_write(tmp_path) -> None:
    """``bash -c 'cat > /tmp/testmu-* << …'`` writes via executor /files/write."""
    ws = str(tmp_path / "exec" / "sessA")
    os.makedirs(ws)

    script = (
        "cat > /tmp/testmu-your-app-layout/package.json << 'PKGJSON' "
        '{ "name": "your-app-layout-tests" } PKGJSON'
    )
    mock_response = MagicMock()
    mock_response.json.return_value = {
        "success": True,
        "path": os.path.join(ws, "testmu-your-app-layout", "package.json"),
    }
    mock_response.raise_for_status.return_value = None

    token = sw._session_ctx.set(("sessA", ws))
    with (
        patch.object(clt.settings, "CODE_EXECUTOR_URL", "http://code-executor:8001"),
        patch.object(clt.settings, "CODE_EXECUTOR_SECRET", "test-secret"),
        patch(
            "src.tools.executor_client._get_sync_client",
            _bind_async_client(mock_response),
        ),
    ):
        try:
            out = clt.run_command(["bash", "-c", script])
        finally:
            sw._session_ctx.reset(token)

    assert out == "Wrote /tmp/testmu-your-app-layout/package.json"  # nosec
    payload = _BOUND_CLIENT.post.call_args.kwargs["json"]
    assert payload["path"] == os.path.join(ws, "testmu-your-app-layout", "package.json")  # nosec
    assert "your-app-layout-tests" in payload["content"]  # nosec


def test_run_command_remaps_ls_tmp_to_session_workspace(tmp_path) -> None:
    """``ls /tmp`` lists the session workspace on code-executor."""
    ws = str(tmp_path / "exec" / "sessA")
    os.makedirs(ws)

    mock_response = MagicMock()
    mock_response.json.return_value = {
        "stdout": "testmu-your-app-layout\n",
        "stderr": "",
        "exit_code": 0,
    }
    mock_response.raise_for_status.return_value = None

    token = sw._session_ctx.set(("sessA", ws))
    with (
        patch.object(clt.settings, "CODE_EXECUTOR_URL", "http://code-executor:8001"),
        patch.object(clt.settings, "CODE_EXECUTOR_SECRET", "test-secret"),
        patch(
            "src.tools.executor_client._get_sync_client",
            _bind_async_client(mock_response),
        ),
    ):
        try:
            out = clt.run_command(["ls", "/tmp"])
        finally:
            sw._session_ctx.reset(token)

    assert "testmu-your-app-layout" in out  # nosec
    payload = _BOUND_CLIENT.post.call_args.kwargs["json"]
    assert payload["command"] == ["ls", ws]  # nosec


def test_file_write_routes_through_executor_when_session_bound() -> None:
    """write_file POSTs to /files/write instead of touching the local filesystem."""
    mock_response = MagicMock()
    mock_response.json.return_value = {
        "success": True,
        "path": "/workspace/exec/sessA/f.py",
    }
    mock_response.raise_for_status.return_value = None

    token = sw._session_ctx.set(("sessA", "/workspace/exec/sessA"))
    with (
        patch.object(fsc.settings, "CODE_EXECUTOR_URL", "http://code-executor:8001"),
        patch(
            "src.tools.executor_client._get_sync_client",
            _bind_async_client(mock_response),
        ),
    ):
        try:
            result = fsc.write_file(
                "/workspace/exec/sessA/f.py",
                "content",
                is_path_allowed=lambda _: True,
                is_git_directory=lambda _: False,
                beautify_content=lambda c: c,
            )
        finally:
            sw._session_ctx.reset(token)

    assert result.get("success") is True  # nosec
    _BOUND_CLIENT.post.assert_called_once()
    url = _BOUND_CLIENT.post.call_args.args[0]
    assert url.endswith("/files/write")  # nosec


def test_file_write_rejects_local_fallback_outside_session_workspace(
    tmp_path,
) -> None:
    """When a session is bound, writes outside the workspace must not hit local disk."""
    ws = tmp_path / "exec" / "sessA"
    ws.mkdir(parents=True)
    outside = Path("/app/allowed_but_outside/f.py")

    token = sw._session_ctx.set(("sessA", str(ws)))
    with (
        patch.object(fsc.settings, "CODE_EXECUTOR_URL", "http://code-executor:8001"),
        patch(
            "src.tools.executor_client._get_sync_client",
            _bind_async_client(MagicMock()),
        ),
    ):
        try:
            result = fsc.write_file(
                str(outside),
                "content",
                is_path_allowed=lambda _: True,
                is_git_directory=lambda _: False,
                beautify_content=lambda c: c,
            )
        finally:
            sw._session_ctx.reset(token)

    _BOUND_CLIENT.post.assert_not_called()
    assert "error" in result  # nosec
    assert "session workspace" in result["error"].lower()  # nosec
    assert not outside.exists()  # nosec


def test_run_command_fails_without_executor_url(tmp_path) -> None:
    """run_command returns an error when CODE_EXECUTOR_URL is not set."""
    ws = str(tmp_path / "exec" / "sessA")
    os.makedirs(ws)

    token = sw._session_ctx.set(("sessA", ws))
    with patch.object(clt.settings, "CODE_EXECUTOR_URL", ""):
        try:
            out = clt.run_command(["git", "status"], working_directory=ws)
        finally:
            sw._session_ctx.reset(token)

    assert out.startswith("Error:")  # nosec


def test_run_command_fails_without_workspace() -> None:
    """run_command returns an error when no session workspace is bound."""
    with patch.object(clt.settings, "CODE_EXECUTOR_URL", "http://code-executor:8001"):
        out = clt.run_command(["git", "status"])

    assert out.startswith("Error:")  # nosec


def test_run_command_rejects_repo_git_without_working_directory(tmp_path) -> None:
    """Repo Git must not silently execute at the non-repository session root."""
    ws = str(tmp_path / "exec" / "sessA")
    os.makedirs(ws)

    token = sw._session_ctx.set(("sessA", ws))
    with (
        patch.object(clt.settings, "CODE_EXECUTOR_URL", "http://code-executor:8001"),
        patch(
            "src.tools.executor_client._get_sync_client",
            _bind_async_client(MagicMock()),
        ),
    ):
        try:
            out = clt.run_command(["git", "status"])
        finally:
            sw._session_ctx.reset(token)

    assert "requires working_directory" in out  # nosec
    assert "clone_repository" in out  # nosec
    _BOUND_CLIENT.post.assert_not_called()


def test_is_path_within_allowed_dirs_falls_back_outside_bound_workspace(
    tmp_path,
) -> None:
    """A path outside the bound session workspace still honors the allow-list.

    Regression test: tools like the Code Reviewer clone repos into their own
    local temp directory (not the executor's per-session workspace). A
    session workspace is bound for every agent request, so this path must
    not be blanket-denied — it should fall back to the allow-list, exactly
    as it behaved before any workspace was bound.
    """
    ws = tmp_path / "exec" / "sessA"
    ws.mkdir(parents=True)
    local_clone = tmp_path / "pr_review_xyz" / "repo" / "file.py"
    local_clone.parent.mkdir(parents=True)

    token = sw._session_ctx.set(("sessA", str(ws)))
    try:
        assert fsc.is_path_within_allowed_dirs(  # nosec
            str(local_clone), [str(tmp_path)], allow_system_temp=False
        )
        # Still confined to the bound workspace for paths that *are* under it.
        assert fsc.is_path_within_allowed_dirs(  # nosec
            str(ws / "f.txt"), [], allow_system_temp=False
        )
        # Paths that are neither in the workspace nor the allow-list stay denied.
        assert not fsc.is_path_within_allowed_dirs(  # nosec
            "/app/outside.txt",
            [str(tmp_path)],
            allow_system_temp=False,
        )
    finally:
        sw._session_ctx.reset(token)


def test_file_read_stays_local_when_path_outside_session_workspace(tmp_path) -> None:
    """Reading a file outside the bound workspace must not hit the executor.

    Regression test for the Code Reviewer's clone_repository flow: its
    cloned PR files live outside the executor-managed workspace, so reads
    must fall back to local filesystem access instead of forwarding to a
    code-executor pod that never mounted that directory.
    """
    ws = tmp_path / "exec" / "sessA"
    ws.mkdir(parents=True)
    outside_root = Path.home() / ".core_automation_test_outside"
    local_file = outside_root / "pr_review_xyz" / "repo" / "file.py"
    local_file.parent.mkdir(parents=True, exist_ok=True)
    local_file.write_text("print('hello')\n")

    token = sw._session_ctx.set(("sessA", str(ws)))
    with patch(
        "src.tools.executor_client._get_sync_client",
        _bind_async_client(MagicMock()),
    ):
        try:
            enc = MagicMock()
            enc.encode.side_effect = lambda s: [0] * len(s)
            lines, total_lines, lines_read, _tokens, _hit_max, _hit_token = (
                fsc.read_file_content(
                    str(local_file),
                    0,
                    False,
                    0,
                    enc,
                    max_token_length=10_000,
                    logger=MagicMock(),
                )
            )
        finally:
            sw._session_ctx.reset(token)
            local_file.unlink(missing_ok=True)
            for parent in (local_file.parent, local_file.parent.parent, outside_root):
                try:
                    parent.rmdir()
                except OSError:
                    pass

    _BOUND_CLIENT.post.assert_not_called()
    assert total_lines == 1  # nosec
    assert lines_read == 1  # nosec
    assert lines == ["print('hello')\n"]  # nosec


if __name__ == "__main__":
    import subprocess

    raise SystemExit(
        subprocess.call([sys.executable, "-m", "pytest", "-q", __file__])  # nosec
    )
