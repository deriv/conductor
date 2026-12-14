"""Unit tests for discovery_agent.tools.github — screenshot upload helpers."""

import base64
import json
import subprocess
import uuid
from collections.abc import Generator
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

import discovery_agent.tools.github as gh_module
from discovery_agent.tools.github import (
    _coerce_str_list,
    _ensure_labels_exist,
    _format_issue_created_response,
    assign_github_issue,
    close_github_issue,
    comment_on_github_issue,
    create_github_issue,
    create_github_label,
    create_pull_request,
    fetch_github_issue,
    list_github_issues,
    list_github_labels,
    upload_screenshot_to_github,
)
from src.tools import file_system_common
from src.utils import session_workspace
from src.utils.command_line_allowed_paths import is_command_safe
from src.utils.command_line_tmp_only import is_command_safe as is_tmp_command_safe

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def mock_logger() -> Generator[MagicMock]:
    with patch.object(gh_module, "logger") as mock:
        yield mock


@pytest.fixture
def fake_media_dir(tmp_path: Path) -> Path:
    """Temporary directory used as BROWSER_MEDIA_PATH."""
    media_dir = tmp_path / "browser-media"
    media_dir.mkdir()
    return media_dir


@pytest.fixture
def fake_screenshot(fake_media_dir: Path) -> Path:
    """Write a minimal PNG inside the media dir and return its path."""
    img_path = fake_media_dir / "browser" / "screenshot_12345_abcdefgh.png"
    img_path.parent.mkdir(parents=True, exist_ok=True)
    # Minimal 1×1 PNG (67 bytes)
    png_bytes = bytes(
        [
            0x89,
            0x50,
            0x4E,
            0x47,
            0x0D,
            0x0A,
            0x1A,
            0x0A,
            0x00,
            0x00,
            0x00,
            0x0D,
            0x49,
            0x48,
            0x44,
            0x52,
            0x00,
            0x00,
            0x00,
            0x01,
            0x00,
            0x00,
            0x00,
            0x01,
            0x08,
            0x02,
            0x00,
            0x00,
            0x00,
            0x90,
            0x77,
            0x53,
            0xDE,
            0x00,
            0x00,
            0x00,
            0x0C,
            0x49,
            0x44,
            0x41,
            0x54,
            0x08,
            0xD7,
            0x63,
            0xF8,
            0xCF,
            0xC0,
            0x00,
            0x00,
            0x00,
            0x02,
            0x00,
            0x01,
            0xE2,
            0x21,
            0xBC,
            0x33,
            0x00,
            0x00,
            0x00,
            0x00,
            0x49,
            0x45,
            0x4E,
            0x44,
            0xAE,
            0x42,
            0x60,
            0x82,
        ]
    )
    img_path.write_bytes(png_bytes)
    return img_path


def test_list_github_issues_uses_github_app_rest_api(monkeypatch) -> None:
    monkeypatch.setattr(
        gh_module.github_app_auth, "installation_token", lambda owner: "app-token"
    )
    calls: list[dict] = []

    class _Response:
        status_code = 200
        text = "ok"

        def json(self) -> list[dict]:
            return [
                {
                    "number": 21,
                    "title": "Crash on upload",
                    "state": "open",
                    "body": "details",
                    "html_url": "https://github.com/org/repo/issues/21",
                    "labels": [{"name": "qa_bughunt_2", "color": "ff0000"}],
                    "assignees": [{"login": "octocat"}],
                    "user": {"login": "bot"},
                    "created_at": "2026-07-07T10:00:00Z",
                    "updated_at": "2026-07-07T11:00:00Z",
                }
            ]

    def fake_get(url, **kwargs):
        calls.append({"url": url, **kwargs})
        return _Response()

    monkeypatch.setattr(gh_module.httpx, "get", fake_get)

    result = json.loads(
        list_github_issues("org", "repo", state="all", labels=["qa_bughunt_2"])
    )

    assert calls[0]["url"] == "https://api.github.com/repos/org/repo/issues"
    assert calls[0]["headers"]["Authorization"] == "Bearer app-token"
    assert calls[0]["params"]["labels"] == "qa_bughunt_2"
    assert result[0]["number"] == 21
    assert result[0]["html_url"] == "https://github.com/org/repo/issues/21"


def test_list_github_issues_search_uses_search_api(monkeypatch) -> None:
    monkeypatch.setattr(
        gh_module.github_app_auth, "installation_token", lambda owner: "app-token"
    )
    calls: list[dict] = []

    class _SearchResponse:
        status_code = 200
        text = "ok"

        def json(self) -> dict:
            return {
                "total_count": 1,
                "items": [
                    {
                        "number": 99,
                        "title": "Login button broken on checkout",
                        "state": "open",
                        "body": "Cannot continue",
                        "html_url": "https://github.com/org/repo/issues/99",
                        "labels": [{"name": "bug"}],
                        "assignees": [],
                        "user": {"login": "bot"},
                        "created_at": "2026-07-07T10:00:00Z",
                        "updated_at": "2026-07-07T11:00:00Z",
                    }
                ],
            }

    def fake_get(url, **kwargs):
        calls.append({"url": url, **kwargs})
        return _SearchResponse()

    monkeypatch.setattr(gh_module.httpx, "get", fake_get)

    result = json.loads(
        list_github_issues(
            "org", "repo", state="all", search="  login   button  ", labels=["bug"]
        )
    )

    assert calls[0]["url"] == "https://api.github.com/search/issues"
    q = calls[0]["params"]["q"]
    assert "repo:org/repo" in q
    assert "is:issue" in q
    assert "label:bug" in q
    assert "login button" in q
    assert result[0]["number"] == 99
    assert result[0]["title"] == "Login button broken on checkout"


def test_list_github_issues_search_falls_back_on_search_api_failure(
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        gh_module.github_app_auth, "installation_token", lambda owner: "app-token"
    )
    calls: list[str] = []

    class _FailSearch:
        status_code = 403
        text = "rate limited"

        def json(self) -> dict:
            return {"message": "API rate limit exceeded"}

    class _ListResponse:
        status_code = 200
        text = "ok"

        def json(self) -> list[dict]:
            return [
                {
                    "number": 7,
                    "title": "Checkout login fails",
                    "state": "open",
                    "body": "login button unresponsive",
                    "html_url": "https://github.com/org/repo/issues/7",
                    "labels": [],
                    "assignees": [],
                    "user": {"login": "bot"},
                    "created_at": "2026-07-07T10:00:00Z",
                    "updated_at": "2026-07-07T11:00:00Z",
                }
            ]

    def fake_get(url, **kwargs):
        calls.append(url)
        if "/search/issues" in url:
            return _FailSearch()
        return _ListResponse()

    monkeypatch.setattr(gh_module.httpx, "get", fake_get)

    result = json.loads(
        list_github_issues("org", "repo", state="all", search="login button")
    )

    assert any("/search/issues" in u for u in calls)
    assert any("/repos/org/repo/issues" in u for u in calls)
    assert result[0]["number"] == 7


def test_is_allowed_screenshot_path_accepts_bug_search_evidence(
    tmp_path: Path, monkeypatch
) -> None:
    workspace = tmp_path / "exec" / "sess1"
    evidence = workspace / "bug-search" / "home-checkout" / "audit" / "evidence"
    evidence.mkdir(parents=True)
    shot = evidence / "F01_error.png"
    shot.write_bytes(b"fake")

    monkeypatch.setattr(gh_module, "current_session_workspace", lambda: str(workspace))
    monkeypatch.setattr(
        gh_module.settings, "BROWSER_MEDIA_PATH", str(tmp_path / "media")
    )

    assert gh_module._is_allowed_screenshot_path(shot.resolve()) is True
    # CI pytest tmp lives under /tmp, which is an allowed savePath root — use a
    # path outside both BROWSER_MEDIA_PATH and /tmp for the negative case.
    outside = Path("/etc/passwd")
    assert gh_module._is_allowed_screenshot_path(outside.resolve()) is False


def test_upload_screenshot_reads_session_evidence_from_executor(
    tmp_path: Path, monkeypatch
) -> None:
    """Bug-search evidence lives on the code-executor volume, not conductor's disk.

    Reading it with ``Path.read_bytes`` made every quality-check screenshot fail
    with "File not found" and fall back to a text reference in the issue body.
    """
    monkeypatch.setattr(
        session_workspace.settings, "CODE_EXECUTOR_WORKSPACE_PATH", str(tmp_path)
    )
    workspace = session_workspace.bind_session_workspace("sess1")
    evidence_path = (
        f"{workspace}/bug-search/test-home/audit/evidence/12_desktop_ask_amy_open.png"
    )
    assert not Path(evidence_path).exists()

    def fake_executor_op(endpoint: str, payload: dict) -> dict:
        assert endpoint == "read_binary"
        assert payload["path"] == evidence_path
        return {"content_base64": base64.b64encode(b"PNG-BYTES").decode("ascii")}

    monkeypatch.setattr(file_system_common, "_executor_file_op", fake_executor_op)
    monkeypatch.setattr(
        gh_module.settings, "CORE_AUTOMATION_SUPABASE_URL", "https://xyz.supabase.co"
    )
    monkeypatch.setattr(gh_module.settings, "CORE_AUTOMATION_SUPABASE_API_KEY", "key")
    mock_client = MagicMock()
    monkeypatch.setattr(gh_module, "create_client", lambda url, key: mock_client)
    mock_client.storage.from_().get_public_url.return_value = "https://public/shot.png"

    try:
        result = upload_screenshot_to_github(evidence_path, "owner", "repo")
    finally:
        session_workspace.release_session_workspace()

    assert result == "https://public/shot.png"
    assert mock_client.storage.from_().upload.call_args.kwargs["file"] == b"PNG-BYTES"


def test_upload_screenshot_reads_browser_media_locally_when_session_is_bound(
    tmp_path: Path, fake_media_dir: Path, fake_screenshot: Path, monkeypatch
) -> None:
    """Browser-media captures stay on conductor's disk even with a session bound.

    BROWSER_MEDIA_PATH defaults to /tmp/browser-media, and /tmp is otherwise
    remapped onto the code-executor workspace — so routing these reads to the
    executor found nothing and every screenshot fell back to "(upload failed)".
    """
    monkeypatch.setattr(
        session_workspace.settings, "CODE_EXECUTOR_WORKSPACE_PATH", str(tmp_path)
    )
    session_workspace.bind_session_workspace("sess1")

    def fail_executor_op(endpoint: str, payload: dict) -> dict:
        raise AssertionError(f"executor must not be called: {endpoint} {payload}")

    monkeypatch.setattr(file_system_common, "_executor_file_op", fail_executor_op)
    monkeypatch.setattr(gh_module.settings, "BROWSER_MEDIA_PATH", str(fake_media_dir))
    monkeypatch.setattr(
        gh_module.settings, "CORE_AUTOMATION_SUPABASE_URL", "https://xyz.supabase.co"
    )
    monkeypatch.setattr(gh_module.settings, "CORE_AUTOMATION_SUPABASE_API_KEY", "key")
    mock_client = MagicMock()
    monkeypatch.setattr(gh_module, "create_client", lambda url, key: mock_client)
    mock_client.storage.from_().get_public_url.return_value = "https://public/shot.png"

    try:
        result = upload_screenshot_to_github(str(fake_screenshot), "owner", "repo")
    finally:
        session_workspace.release_session_workspace()

    assert result == "https://public/shot.png"
    assert (
        mock_client.storage.from_().upload.call_args.kwargs["file"]
        == fake_screenshot.read_bytes()
    )


def test_fetch_github_issue_uses_github_app_rest_api(monkeypatch) -> None:
    monkeypatch.setattr(
        gh_module.github_app_auth, "installation_token", lambda owner: "app-token"
    )
    calls: list[str] = []

    class _IssueResponse:
        status_code = 200
        text = "ok"

        def json(self) -> dict:
            return {
                "number": 21,
                "title": "Crash on upload",
                "state": "closed",
                "state_reason": "not_planned",
                "body": "fixed",
                "html_url": "https://github.com/org/repo/issues/21",
                "labels": [],
                "assignees": [],
                "user": {"login": "bot"},
                "created_at": "2026-07-07T10:00:00Z",
                "updated_at": "2026-07-07T11:00:00Z",
            }

    class _CommentsResponse:
        status_code = 200
        text = "ok"

        def json(self) -> list[dict]:
            return [{"body": "done", "user": {"login": "dev"}}]

    def fake_get(url, **kwargs):
        assert kwargs["headers"]["Authorization"] == "Bearer app-token"
        calls.append(url)
        if url.endswith("/comments"):
            return _CommentsResponse()
        return _IssueResponse()

    monkeypatch.setattr(gh_module.httpx, "get", fake_get)

    result = json.loads(fetch_github_issue("org", "repo", 21))

    assert calls == [
        "https://api.github.com/repos/org/repo/issues/21",
        "https://api.github.com/repos/org/repo/issues/21/comments",
    ]
    assert result["number"] == 21
    assert result["state"] == "closed"
    assert result["state_reason"] == "not_planned"
    assert result["comments"][0]["body"] == "done"


# ---------------------------------------------------------------------------
# switch_branch — local and shallow-clone branch handling
# ---------------------------------------------------------------------------


class TestSwitchBranch:
    def test_remote_branch_commands_pass_executor_security_validation(self) -> None:
        branch = "qa/new-branch"
        commands = [
            ["git", "branch", "--list", branch],
            ["git", "ls-remote", "--heads", "origin", f"refs/heads/{branch}"],
            [
                "git",
                "fetch",
                "origin",
                f"+refs/heads/{branch}:refs/remotes/origin/{branch}",
            ],
            ["git", "config", "--get-all", "remote.origin.fetch"],
            ["git", "remote", "set-branches", "--add", "origin", "*"],
            ["git", "checkout", "--track", f"origin/{branch}"],
        ]

        assert all(is_command_safe(command) for command in commands)  # nosec
        assert all(is_tmp_command_safe(command) for command in commands)  # nosec

    @patch.object(gh_module, "_run_shell_command", side_effect=["* qa/existing\n", ""])
    def test_checks_out_existing_local_branch(self, mock_run: MagicMock) -> None:
        result = gh_module.switch_branch("/repo", "qa/existing")

        assert result == "Switched to branch 'qa/existing'."  # nosec
        assert [call.args[0] for call in mock_run.call_args_list] == [
            ["git", "branch", "--list", "qa/existing"],
            ["git", "checkout", "qa/existing"],
        ]

    @patch.object(gh_module, "_run_shell_command", side_effect=["", "", "", "", ""])
    def test_fetches_exact_remote_ref_before_tracking_checkout(
        self, mock_run: MagicMock
    ) -> None:
        branch = "qa/new-branch"

        result = gh_module.switch_branch("/repo", branch)

        assert result == (  # nosec
            "Switched to branch 'qa/new-branch' (tracked from origin/qa/new-branch)."
        )
        assert [call.args[0] for call in mock_run.call_args_list] == [
            ["git", "branch", "--list", branch],
            [
                "git",
                "fetch",
                "origin",
                "+refs/heads/qa/new-branch:refs/remotes/origin/qa/new-branch",
            ],
            ["git", "config", "--get-all", "remote.origin.fetch"],
            [
                "git",
                "remote",
                "set-branches",
                "--add",
                "origin",
                "*",
            ],
            ["git", "checkout", "--track", "origin/qa/new-branch"],
        ]

    @patch.object(
        gh_module,
        "_run_shell_command",
        side_effect=["", "Command failed: couldn't find remote ref"],
    )
    def test_returns_clear_error_when_remote_branch_is_missing(
        self, mock_run: MagicMock
    ) -> None:
        result = gh_module.switch_branch("/repo", "qa/missing")

        assert result == (  # nosec
            "Failed to switch to branch 'qa/missing': fetch failed — "
            "Command failed: couldn't find remote ref"
        )
        assert len(mock_run.call_args_list) == 2  # nosec

    def test_switches_remote_branch_from_single_branch_shallow_clone(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        source = tmp_path / "source"
        remote = tmp_path / "remote.git"
        clone = tmp_path / "clone"
        branch = "qa/developers-your-org-static-hunt-2026-08-11"

        source.mkdir()
        self._git(source, "init", "-b", "main")
        self._git(source, "config", "user.name", "Test User")
        self._git(source, "config", "user.email", "test@example.com")
        (source / "README.md").write_text("main\n", encoding="utf-8")
        self._git(source, "add", "README.md")
        self._git(source, "commit", "-m", "initial")
        self._git(source, "checkout", "-b", branch)
        (source / "branch.txt").write_text("branch\n", encoding="utf-8")
        self._git(source, "add", "branch.txt")
        self._git(source, "commit", "-m", "branch commit")
        self._git(source, "checkout", "main")

        self._git(tmp_path, "clone", "--bare", str(source), str(remote))
        self._git(
            tmp_path,
            "clone",
            "--depth",
            "1",
            "--branch",
            "main",
            remote.resolve().as_uri(),
            str(clone),
        )
        assert branch not in self._git(clone, "branch", "-r")  # nosec
        initial_fetch_mappings = self._git(
            clone, "config", "--get-all", "remote.origin.fetch"
        ).splitlines()

        monkeypatch.setattr(gh_module, "_run_shell_command", self._run_git_tool)

        missing_result = gh_module.switch_branch(str(clone), "qa/missing")
        assert missing_result.startswith(  # nosec
            "Failed to switch to branch 'qa/missing': fetch failed"
        )
        assert (  # nosec
            self._git(clone, "config", "--get-all", "remote.origin.fetch").splitlines()
            == initial_fetch_mappings
        )

        result = gh_module.switch_branch(str(clone), branch)

        assert (
            result == f"Switched to branch '{branch}' (tracked from origin/{branch})."
        )  # nosec
        assert self._git(clone, "branch", "--show-current").strip() == branch  # nosec
        assert (  # nosec
            self._git(
                clone,
                "rev-parse",
                "--abbrev-ref",
                "--symbolic-full-name",
                "@{upstream}",
            ).strip()
            == f"origin/{branch}"
        )
        fetch_mappings = self._git(
            clone, "config", "--get-all", "remote.origin.fetch"
        ).splitlines()
        assert fetch_mappings == [  # nosec
            *initial_fetch_mappings,
            "+refs/heads/*:refs/remotes/origin/*",
        ]
        self._git(remote, "update-ref", "-d", f"refs/heads/{branch}")
        self._git(clone, "fetch", "origin")

    @staticmethod
    def _git(cwd: Path, *args: str) -> str:
        result = subprocess.run(  # nosec
            ["git", *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            check=True,
        )
        return result.stdout

    @staticmethod
    def _run_git_tool(
        command: list[str],
        working_directory: str | None = None,
        input_text: str | None = None,
        env_vars: dict[str, str] | None = None,
    ) -> str:
        del input_text, env_vars
        result = subprocess.run(  # nosec
            command,
            cwd=working_directory,
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode == 0:
            return result.stdout
        return (
            f"Command failed with return code {result.returncode}\n"
            f"stdout: {result.stdout}\nstderr: {result.stderr}"
        )


# ---------------------------------------------------------------------------
# clone_repository — executor workspace integration
# ---------------------------------------------------------------------------


class TestCloneRepository:
    @patch.object(gh_module, "validate_github_organization", return_value=True)
    @patch.object(gh_module, "call_executor_file_op")
    @patch.object(gh_module, "run_command", return_value="")
    @patch.object(gh_module, "current_session_name", return_value="sess-1")
    def test_clone_uses_executor_workspace_when_session_bound(
        self,
        _mock_session: MagicMock,
        mock_run_command: MagicMock,
        mock_file_op: MagicMock,
        _mock_validate: MagicMock,
    ) -> None:
        def _file_op(endpoint: str, payload: dict) -> dict:
            if endpoint == "list":
                return {"items": []}
            return {}

        mock_file_op.side_effect = _file_op

        with (
            patch.object(
                gh_module.settings, "CODE_EXECUTOR_WORKSPACE_PATH", "/workspace"
            ),
            patch.object(
                gh_module,
                "session_clone_paths",
                return_value=(
                    "/workspace/exec/sess-1/clones/your-org",
                    "/workspace/exec/sess-1/clones/your-org/home-app",
                ),
            ),
            patch.object(gh_module, "_is_git_work_tree", return_value=False),
        ):
            repo_path = gh_module.clone_repository(
                "https://github.com/your-org/home-app.git", depth=1
            )

        assert repo_path.endswith("/home-app")  # nosec
        assert "/workspace/exec/sess-1/clones/your-org/home-app" == repo_path  # nosec
        clone_cmd = mock_run_command.call_args.args[0]
        assert clone_cmd[-1] == repo_path  # nosec
        assert clone_cmd[-2].endswith("home-app.git")  # nosec
        write_paths = [
            c.args[1]["path"]
            for c in mock_file_op.call_args_list
            if c.args[0] == "write"
        ]
        assert any(p.endswith("/home-app/.env") for p in write_paths)  # nosec
        assert any(p.endswith("/playwright/.env.staging") for p in write_paths)  # nosec
        assert any(p.endswith("/playwright/.env.production") for p in write_paths)  # nosec


class TestCreatePullRequest:
    """create_pull_request must never assume 'main'/'master' is the real default."""

    @patch.object(
        gh_module, "_run_shell_command", return_value="https://github.com/o/r/pull/9"
    )
    @patch.object(gh_module, "get_repository_default_branch", return_value="develop")
    @patch.object(
        gh_module.github_app_auth, "installation_token", return_value="app-token"
    )
    def test_resolves_placeholder_base_to_repo_default_branch(
        self,
        mock_token: MagicMock,
        mock_default_branch: MagicMock,
        mock_run: MagicMock,
    ) -> None:
        result = create_pull_request("o/r", "main", "feature", "Title", "Body")

        assert result == "https://github.com/o/r/pull/9"  # nosec
        mock_token.assert_called_once_with("o")
        mock_default_branch.assert_called_once_with("app-token", "o", "r")
        assert (
            mock_run.call_args.args[0][mock_run.call_args.args[0].index("--base") + 1]
            == "develop"
        )  # nosec

    @patch.object(
        gh_module, "_run_shell_command", return_value="https://github.com/o/r/pull/9"
    )
    @patch.object(gh_module, "get_repository_default_branch")
    def test_keeps_explicit_non_placeholder_base(
        self, mock_default_branch: MagicMock, mock_run: MagicMock
    ) -> None:
        result = create_pull_request("o/r", "release", "feature", "Title", "Body")

        assert result == "https://github.com/o/r/pull/9"  # nosec
        mock_default_branch.assert_not_called()
        assert (
            mock_run.call_args.args[0][mock_run.call_args.args[0].index("--base") + 1]
            == "release"
        )  # nosec

    def test_empty_head_is_rejected_without_requiring_base(self) -> None:
        result = create_pull_request("o/r", "", "", "Title", "Body")

        assert "Head branch must be specified" in result  # nosec


class TestWritePlaywrightEnvFile:
    def test_provisions_testmu_sdk_aliases(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(gh_module.tempfile, "gettempdir", lambda: str(tmp_path))
        monkeypatch.setenv("TESTMU_USERNAME", "testmu-user")
        monkeypatch.setenv("TESTMU_ACCESS_KEY", "testmu-key")
        monkeypatch.setattr(gh_module.settings, "DISCOVERY_PRODUCTION_BASE_URL", None)
        repo = tmp_path / "quality-automation"
        repo.mkdir()

        gh_module._write_playwright_env_file(str(repo), session_name=None)

        text = (repo / ".env").read_text()
        assert "TESTMU_USERNAME=testmu-user" in text  # nosec
        assert "TESTMU_ACCESS_KEY=testmu-key" in text  # nosec
        assert "LT_USERNAME=testmu-user" in text  # nosec
        assert "LT_ACCESS_KEY=testmu-key" in text  # nosec
        assert "LAMBDATEST_USERNAME=testmu-user" in text  # nosec
        assert "LAMBDATEST_ACCESS_KEY=testmu-key" in text  # nosec

    def test_omits_base_url_when_discovery_urls_unset(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(gh_module.tempfile, "gettempdir", lambda: str(tmp_path))
        monkeypatch.delenv("BASE_URL", raising=False)
        monkeypatch.setattr(gh_module.settings, "DISCOVERY_STAGING_BASE_URL", None)
        monkeypatch.setattr(gh_module.settings, "DISCOVERY_PRODUCTION_BASE_URL", None)
        repo = tmp_path / "home-app"
        (repo / "playwright").mkdir(parents=True)

        gh_module._write_playwright_env_file(str(repo), session_name=None)

        root_env = (repo / ".env").read_text()
        staging = (repo / "playwright" / ".env.staging").read_text()
        production = (repo / "playwright" / ".env.production").read_text()
        assert "CI=true" in root_env  # nosec
        assert "BASE_URL=" not in root_env  # nosec
        assert production == root_env  # nosec
        assert "BASE_URL=" not in staging  # nosec
        assert "CI=true" in staging  # nosec

    def test_staging_and_production_use_discovery_settings(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(gh_module.tempfile, "gettempdir", lambda: str(tmp_path))
        monkeypatch.delenv("BASE_URL", raising=False)
        monkeypatch.setattr(
            gh_module.settings,
            "DISCOVERY_STAGING_BASE_URL",
            "https://staging.example.com",
        )
        monkeypatch.setattr(
            gh_module.settings,
            "DISCOVERY_PRODUCTION_BASE_URL",
            "https://prod.example.com",
        )
        repo = tmp_path / "home-app"
        (repo / "playwright").mkdir(parents=True)

        gh_module._write_playwright_env_file(str(repo), session_name=None)

        root_env = (repo / ".env").read_text()
        staging = (repo / "playwright" / ".env.staging").read_text()
        production = (repo / "playwright" / ".env.production").read_text()
        assert "BASE_URL=https://prod.example.com" in root_env  # nosec
        assert "BASE_URL=https://prod.example.com" in production  # nosec
        assert "BASE_URL=https://staging.example.com" in staging  # nosec
        assert staging != production  # nosec

    def test_base_url_env_override_wins_everywhere(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(gh_module.tempfile, "gettempdir", lambda: str(tmp_path))
        monkeypatch.setenv("BASE_URL", "https://hunt.example.com")
        monkeypatch.setattr(
            gh_module.settings,
            "DISCOVERY_STAGING_BASE_URL",
            "https://staging.example.com",
        )
        monkeypatch.setattr(
            gh_module.settings,
            "DISCOVERY_PRODUCTION_BASE_URL",
            "https://prod.example.com",
        )
        repo = tmp_path / "home-app"
        (repo / "playwright").mkdir(parents=True)

        gh_module._write_playwright_env_file(str(repo), session_name=None)

        for name in (".env", "playwright/.env.staging", "playwright/.env.production"):
            text = (repo / name).read_text()
            assert "BASE_URL=https://hunt.example.com" in text  # nosec
            assert "staging.example.com" not in text  # nosec
            assert "prod.example.com" not in text  # nosec

    def test_writes_only_root_env_when_no_playwright_dir(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(gh_module.tempfile, "gettempdir", lambda: str(tmp_path))
        monkeypatch.delenv("BASE_URL", raising=False)
        monkeypatch.setattr(gh_module.settings, "DISCOVERY_PRODUCTION_BASE_URL", None)
        repo = tmp_path / "other-repo"
        repo.mkdir()

        gh_module._write_playwright_env_file(str(repo), session_name=None)

        assert (repo / ".env").is_file()  # nosec
        assert "BASE_URL=" not in (repo / ".env").read_text()  # nosec
        assert not (repo / "playwright" / ".env.staging").exists()  # nosec


# ---------------------------------------------------------------------------
# comment_on_github_issue
# ---------------------------------------------------------------------------


def test_comment_on_github_issue_uses_github_app_rest_api(monkeypatch) -> None:
    monkeypatch.setattr(
        gh_module.github_app_auth, "installation_token", lambda owner: "app-token"
    )
    post_calls: list[dict] = []

    class _PostResponse:
        status_code = 201
        text = "ok"

        def json(self) -> dict:
            return {
                "id": 12345,
                "html_url": "https://github.com/org/repo/issues/21#issuecomment-12345",
            }

    def fake_post(url, **kwargs):
        post_calls.append({"url": url, **kwargs})
        return _PostResponse()

    monkeypatch.setattr(gh_module.httpx, "post", fake_post)

    result = json.loads(
        comment_on_github_issue("org", "repo", 21, "  Slack source: https://x  ")
    )

    assert post_calls[0]["url"] == (
        "https://api.github.com/repos/org/repo/issues/21/comments"
    )
    assert post_calls[0]["headers"]["Authorization"] == "Bearer app-token"
    assert post_calls[0]["json"] == {"body": "Slack source: https://x"}
    assert result == {
        "issue_number": 21,
        "comment_id": 12345,
        "html_url": "https://github.com/org/repo/issues/21#issuecomment-12345",
        "repository": "org/repo",
    }


def test_comment_on_github_issue_rejects_invalid_inputs() -> None:
    assert comment_on_github_issue("", "repo", 21, "note").startswith(
        "Failed to comment on issue"
    )
    assert comment_on_github_issue("org", "repo", 0, "note").startswith(
        "Failed to comment on issue"
    )
    assert comment_on_github_issue("org", "repo", 21, "   ").startswith(
        "Failed to comment on issue"
    )


def test_comment_on_github_issue_reports_http_failure(monkeypatch) -> None:
    monkeypatch.setattr(
        gh_module.github_app_auth, "installation_token", lambda owner: "app-token"
    )

    class _PostResponse:
        status_code = 500
        text = "server error"

    monkeypatch.setattr(gh_module.httpx, "post", lambda url, **kwargs: _PostResponse())

    result = comment_on_github_issue("org", "repo", 21, "note")

    assert result.startswith("Failed to comment on issue #21")
    assert "HTTP 500" in result


def test_comment_on_github_issue_reports_auth_failure(monkeypatch) -> None:
    def fail_token(owner):
        raise gh_module.github_app_auth.GitHubAppAuthError("missing app config")

    monkeypatch.setattr(gh_module.github_app_auth, "installation_token", fail_token)

    result = comment_on_github_issue("org", "repo", 21, "note")

    assert result.startswith("Failed to comment on issue #21")
    assert "GitHub App authentication failed" in result


# ---------------------------------------------------------------------------
# close_github_issue
# ---------------------------------------------------------------------------


def test_close_github_issue_uses_github_app_rest_api(monkeypatch) -> None:
    monkeypatch.setattr(
        gh_module.github_app_auth, "installation_token", lambda owner: "app-token"
    )

    patch_calls: list[dict] = []

    class _PatchResponse:
        status_code = 200
        text = "ok"

        def json(self) -> dict:
            return {
                "number": 21,
                "state": "closed",
                "html_url": "https://github.com/org/repo/issues/21",
            }

    def fake_patch(url, **kwargs):
        patch_calls.append({"url": url, **kwargs})
        return _PatchResponse()

    monkeypatch.setattr(gh_module.httpx, "patch", fake_patch)

    result = json.loads(close_github_issue("org", "repo", 21))

    assert patch_calls[0]["url"] == "https://api.github.com/repos/org/repo/issues/21"
    assert patch_calls[0]["headers"]["Authorization"] == "Bearer app-token"
    assert patch_calls[0]["json"] == {"state": "closed", "state_reason": "completed"}
    assert result == {
        "issue_number": 21,
        "html_url": "https://github.com/org/repo/issues/21",
        "repository": "org/repo",
        "state": "closed",
    }


def test_close_github_issue_not_planned_posts_comment_first(monkeypatch) -> None:
    monkeypatch.setattr(
        gh_module.github_app_auth, "installation_token", lambda owner: "app-token"
    )

    calls: list[str] = []

    class _CommentResponse:
        status_code = 201
        text = "ok"

    class _PatchResponse:
        status_code = 200
        text = "ok"

        def json(self) -> dict:
            return {"number": 21, "state": "closed", "html_url": "url"}

    def fake_post(url, **kwargs):
        calls.append("post")
        assert kwargs["json"] == {"body": "Duplicate of #40."}
        return _CommentResponse()

    def fake_patch(url, **kwargs):
        calls.append("patch")
        assert kwargs["json"] == {"state": "closed", "state_reason": "not_planned"}
        return _PatchResponse()

    monkeypatch.setattr(gh_module.httpx, "post", fake_post)
    monkeypatch.setattr(gh_module.httpx, "patch", fake_patch)

    result = close_github_issue(
        "org",
        "repo",
        21,
        state_reason="not_planned",
        comment="Duplicate of #40.",
    )

    assert calls == ["post", "patch"]
    assert json.loads(result)["state"] == "closed"


def test_close_github_issue_rejects_invalid_state_reason() -> None:
    result = close_github_issue("org", "repo", 21, state_reason="bogus")
    assert result.startswith("Failed to close issue")


def test_close_github_issue_rejects_missing_owner_repo() -> None:
    result = close_github_issue("", "repo", 21)
    assert result.startswith("Failed to close issue")


def test_close_github_issue_rejects_non_positive_issue_number() -> None:
    result = close_github_issue("org", "repo", 0)
    assert result.startswith("Failed to close issue")


def test_close_github_issue_comment_failure_is_non_fatal(monkeypatch) -> None:
    monkeypatch.setattr(
        gh_module.github_app_auth, "installation_token", lambda owner: "app-token"
    )

    class _CommentResponse:
        status_code = 422
        text = "comment failed"

    class _PatchResponse:
        status_code = 200
        text = "ok"

        def json(self) -> dict:
            return {"number": 21, "state": "closed", "html_url": "url"}

    monkeypatch.setattr(
        gh_module.httpx, "post", lambda url, **kwargs: _CommentResponse()
    )
    monkeypatch.setattr(
        gh_module.httpx, "patch", lambda url, **kwargs: _PatchResponse()
    )

    result = close_github_issue("org", "repo", 21, comment="note")

    assert json.loads(result)["state"] == "closed"


# ---------------------------------------------------------------------------
# upload_screenshot_to_github — input validation
# ---------------------------------------------------------------------------


class TestUploadScreenshotInputValidation:
    """Tests that cover argument and path validation before any network call."""

    def test_missing_file_path_returns_error(self) -> None:
        result = upload_screenshot_to_github("", "owner", "repo")
        assert result.startswith("Failed")

    def test_path_outside_media_dir_rejected(
        self, fake_media_dir: Path, mock_logger: MagicMock
    ) -> None:
        with patch.object(
            gh_module.settings, "BROWSER_MEDIA_PATH", str(fake_media_dir)
        ):
            result = upload_screenshot_to_github("/etc/passwd", "owner", "repo")
        assert result.startswith("Failed")
        assert "outside the allowed directories" in result

    def test_browser_media_url_path_resolves_to_disk(
        self, fake_screenshot: Path, fake_media_dir: Path, mock_logger: MagicMock
    ) -> None:
        """Agents often pass /browser-media/... URL paths instead of disk paths."""
        rel = fake_screenshot.relative_to(fake_media_dir)
        url_path = f"/browser-media/{rel.as_posix()}"
        with (
            patch.object(gh_module.settings, "BROWSER_MEDIA_PATH", str(fake_media_dir)),
            patch.object(gh_module.settings, "CORE_AUTOMATION_SUPABASE_URL", ""),
            patch.object(gh_module.settings, "CORE_AUTOMATION_SUPABASE_API_KEY", ""),
        ):
            result = upload_screenshot_to_github(url_path, "owner", "repo")
        assert "outside the allowed directories" not in result
        assert "not found" not in result
        assert "CORE_AUTOMATION_SUPABASE_URL" in result

    def test_signed_browser_media_url_path_strips_query(
        self, fake_screenshot: Path, fake_media_dir: Path, mock_logger: MagicMock
    ) -> None:
        rel = fake_screenshot.relative_to(fake_media_dir)
        signed_path = f"/browser-media/{rel.as_posix()}?exp=9999999999&sig=abc123"
        with (
            patch.object(gh_module.settings, "BROWSER_MEDIA_PATH", str(fake_media_dir)),
            patch.object(gh_module.settings, "CORE_AUTOMATION_SUPABASE_URL", ""),
            patch.object(gh_module.settings, "CORE_AUTOMATION_SUPABASE_API_KEY", ""),
        ):
            result = upload_screenshot_to_github(signed_path, "owner", "repo")
        assert "outside the allowed directories" not in result
        assert "not found" not in result
        assert "CORE_AUTOMATION_SUPABASE_URL" in result

    def test_tmp_path_outside_media_dir_accepted(
        self, fake_media_dir: Path, fake_screenshot: Path, mock_logger: MagicMock
    ) -> None:
        """savePath under /tmp/ (e.g. /tmp/h1_bug.png) passes the allow-list."""
        tmp_screenshot = Path("/tmp") / f"h1_bug_{uuid.uuid4().hex}.png"  # nosec
        tmp_screenshot.write_bytes(fake_screenshot.read_bytes())
        try:
            with (
                patch.object(
                    gh_module.settings, "BROWSER_MEDIA_PATH", str(fake_media_dir)
                ),
                patch.object(gh_module.settings, "CORE_AUTOMATION_SUPABASE_URL", ""),
                patch.object(
                    gh_module.settings, "CORE_AUTOMATION_SUPABASE_API_KEY", ""
                ),
            ):
                result = upload_screenshot_to_github(
                    str(tmp_screenshot), "owner", "repo"
                )
            assert "outside the allowed directories" not in result
            assert "CORE_AUTOMATION_SUPABASE_URL" in result
        finally:
            tmp_screenshot.unlink(missing_ok=True)

    def test_nonexistent_file_returns_error(
        self, fake_media_dir: Path, mock_logger: MagicMock
    ) -> None:
        missing = fake_media_dir / "ghost.png"
        with patch.object(
            gh_module.settings, "BROWSER_MEDIA_PATH", str(fake_media_dir)
        ):
            result = upload_screenshot_to_github(str(missing), "owner", "repo")
        assert result.startswith("Failed")
        assert "not found" in result

    def test_path_that_is_directory_returns_error(
        self, fake_media_dir: Path, mock_logger: MagicMock
    ) -> None:
        with patch.object(
            gh_module.settings, "BROWSER_MEDIA_PATH", str(fake_media_dir)
        ):
            result = upload_screenshot_to_github(str(fake_media_dir), "owner", "repo")
        assert result.startswith("Failed")
        assert "not a file" in result

    def test_missing_supabase_credentials_returns_error(
        self, fake_screenshot: Path, fake_media_dir: Path, mock_logger: MagicMock
    ) -> None:
        with (
            patch.object(gh_module.settings, "BROWSER_MEDIA_PATH", str(fake_media_dir)),
            patch.object(gh_module.settings, "CORE_AUTOMATION_SUPABASE_URL", ""),
            patch.object(gh_module.settings, "CORE_AUTOMATION_SUPABASE_API_KEY", ""),
        ):
            result = upload_screenshot_to_github(str(fake_screenshot), "owner", "repo")
        assert result.startswith("Failed")
        assert "CORE_AUTOMATION_SUPABASE_URL" in result


# ---------------------------------------------------------------------------
# upload_screenshot_to_github — Supabase Storage upload flow
# ---------------------------------------------------------------------------


class TestUploadScreenshotSupabaseFlow:
    """Tests for the Supabase Storage upload flow."""

    @patch("discovery_agent.tools.github.create_client")
    def test_successful_upload_returns_public_url(
        self,
        mock_create_client: MagicMock,
        fake_screenshot: Path,
        fake_media_dir: Path,
        mock_logger: MagicMock,
    ) -> None:
        public_url = (
            "https://xyz.supabase.co/storage/v1/object/public/screenshots/shot.png"
        )
        mock_client = MagicMock()
        mock_create_client.return_value = mock_client
        mock_client.storage.from_(
            "screenshots"
        ).get_public_url.return_value = public_url

        with (
            patch.object(gh_module.settings, "BROWSER_MEDIA_PATH", str(fake_media_dir)),
            patch.object(
                gh_module.settings,
                "CORE_AUTOMATION_SUPABASE_URL",
                "https://xyz.supabase.co",
            ),
            patch.object(
                gh_module.settings,
                "CORE_AUTOMATION_SUPABASE_API_KEY",
                "fake-key",
            ),
            patch.object(
                gh_module.settings, "DISCOVERY_SCREENSHOTS_BUCKET", "screenshots"
            ),
        ):
            result = upload_screenshot_to_github(str(fake_screenshot), "owner", "repo")

        assert result == public_url

    @patch("discovery_agent.tools.github.create_client")
    def test_supabase_upload_exception_returns_error(
        self,
        mock_create_client: MagicMock,
        fake_screenshot: Path,
        fake_media_dir: Path,
        mock_logger: MagicMock,
    ) -> None:
        mock_client = MagicMock()
        mock_create_client.return_value = mock_client
        mock_client.storage.from_("screenshots").upload.side_effect = RuntimeError(
            "bucket not found"
        )

        with (
            patch.object(gh_module.settings, "BROWSER_MEDIA_PATH", str(fake_media_dir)),
            patch.object(
                gh_module.settings,
                "CORE_AUTOMATION_SUPABASE_URL",
                "https://xyz.supabase.co",
            ),
            patch.object(
                gh_module.settings,
                "CORE_AUTOMATION_SUPABASE_API_KEY",
                "fake-key",
            ),
            patch.object(
                gh_module.settings, "DISCOVERY_SCREENSHOTS_BUCKET", "screenshots"
            ),
        ):
            result = upload_screenshot_to_github(str(fake_screenshot), "owner", "repo")

        assert result.startswith("Failed")
        assert "bucket not found" in result

    @patch("discovery_agent.tools.github.create_client")
    def test_bucket_auto_created_when_missing(
        self,
        mock_create_client: MagicMock,
        fake_screenshot: Path,
        fake_media_dir: Path,
        mock_logger: MagicMock,
    ) -> None:
        """If the bucket does not exist it should be created as a public bucket."""
        public_url = (
            "https://xyz.supabase.co/storage/v1/object/public/screenshots/shot.png"
        )
        mock_client = MagicMock()
        mock_create_client.return_value = mock_client
        # list_buckets returns an empty list → bucket is missing
        mock_client.storage.list_buckets.return_value = []
        mock_client.storage.from_(
            "screenshots"
        ).get_public_url.return_value = public_url

        with (
            patch.object(gh_module.settings, "BROWSER_MEDIA_PATH", str(fake_media_dir)),
            patch.object(
                gh_module.settings,
                "CORE_AUTOMATION_SUPABASE_URL",
                "https://xyz.supabase.co",
            ),
            patch.object(
                gh_module.settings,
                "CORE_AUTOMATION_SUPABASE_API_KEY",
                "fake-key",
            ),
            patch.object(
                gh_module.settings, "DISCOVERY_SCREENSHOTS_BUCKET", "screenshots"
            ),
        ):
            result = upload_screenshot_to_github(str(fake_screenshot), "owner", "repo")

        mock_client.storage.create_bucket.assert_called_once_with(
            "screenshots", options={"public": True}
        )
        assert result == public_url

    @patch("discovery_agent.tools.github.create_client")
    def test_bucket_not_recreated_when_exists(
        self,
        mock_create_client: MagicMock,
        fake_screenshot: Path,
        fake_media_dir: Path,
        mock_logger: MagicMock,
    ) -> None:
        """create_bucket must NOT be called when the bucket already exists."""
        public_url = (
            "https://xyz.supabase.co/storage/v1/object/public/screenshots/shot.png"
        )
        mock_client = MagicMock()
        mock_create_client.return_value = mock_client
        existing_bucket = MagicMock()
        existing_bucket.name = "screenshots"
        mock_client.storage.list_buckets.return_value = [existing_bucket]
        mock_client.storage.from_(
            "screenshots"
        ).get_public_url.return_value = public_url

        with (
            patch.object(gh_module.settings, "BROWSER_MEDIA_PATH", str(fake_media_dir)),
            patch.object(
                gh_module.settings,
                "CORE_AUTOMATION_SUPABASE_URL",
                "https://xyz.supabase.co",
            ),
            patch.object(
                gh_module.settings,
                "CORE_AUTOMATION_SUPABASE_API_KEY",
                "fake-key",
            ),
            patch.object(
                gh_module.settings, "DISCOVERY_SCREENSHOTS_BUCKET", "screenshots"
            ),
        ):
            upload_screenshot_to_github(str(fake_screenshot), "owner", "repo")

        mock_client.storage.create_bucket.assert_not_called()

    @patch("discovery_agent.tools.github.create_client")
    def test_upload_uses_configured_bucket(
        self,
        mock_create_client: MagicMock,
        fake_screenshot: Path,
        fake_media_dir: Path,
        mock_logger: MagicMock,
    ) -> None:
        """The bucket name from DISCOVERY_SCREENSHOTS_BUCKET must be used."""
        custom_bucket = "my-custom-bucket"
        public_url = (
            "https://xyz.supabase.co/storage/v1/object/public/my-custom-bucket/shot.png"
        )
        mock_client = MagicMock()
        mock_create_client.return_value = mock_client
        mock_client.storage.from_(
            custom_bucket
        ).get_public_url.return_value = public_url

        with (
            patch.object(gh_module.settings, "BROWSER_MEDIA_PATH", str(fake_media_dir)),
            patch.object(
                gh_module.settings,
                "CORE_AUTOMATION_SUPABASE_URL",
                "https://xyz.supabase.co",
            ),
            patch.object(
                gh_module.settings,
                "CORE_AUTOMATION_SUPABASE_API_KEY",
                "fake-key",
            ),
            patch.object(
                gh_module.settings, "DISCOVERY_SCREENSHOTS_BUCKET", custom_bucket
            ),
        ):
            upload_screenshot_to_github(str(fake_screenshot), "owner", "repo")

        mock_create_client.assert_called_once_with(
            "https://xyz.supabase.co", "fake-key"
        )

    @patch("discovery_agent.tools.github.create_client")
    def test_owner_and_repo_do_not_affect_upload(
        self,
        mock_create_client: MagicMock,
        fake_screenshot: Path,
        fake_media_dir: Path,
        mock_logger: MagicMock,
    ) -> None:
        """owner/repo are accepted but not required to differ; upload still works."""
        public_url = (
            "https://xyz.supabase.co/storage/v1/object/public/screenshots/shot.png"
        )
        mock_client = MagicMock()
        mock_create_client.return_value = mock_client
        mock_client.storage.from_(
            "screenshots"
        ).get_public_url.return_value = public_url

        with (
            patch.object(gh_module.settings, "BROWSER_MEDIA_PATH", str(fake_media_dir)),
            patch.object(
                gh_module.settings,
                "CORE_AUTOMATION_SUPABASE_URL",
                "https://xyz.supabase.co",
            ),
            patch.object(
                gh_module.settings,
                "CORE_AUTOMATION_SUPABASE_API_KEY",
                "fake-key",
            ),
            patch.object(
                gh_module.settings, "DISCOVERY_SCREENSHOTS_BUCKET", "screenshots"
            ),
        ):
            result_with_owner = upload_screenshot_to_github(
                str(fake_screenshot), "some-org", "some-repo"
            )
            # Re-write the file so the second upload can read it
            fake_screenshot.write_bytes(fake_screenshot.read_bytes())
            result_empty_owner = upload_screenshot_to_github(
                str(fake_screenshot), "", ""
            )

        assert result_with_owner == public_url
        assert result_empty_owner == public_url


# ---------------------------------------------------------------------------
# create_github_issue — structured JSON response
# ---------------------------------------------------------------------------


class TestFormatIssueCreatedResponse:
    def test_parses_github_issue_url(self) -> None:
        url = "https://github.com/org/repo/issues/42"
        result = json.loads(_format_issue_created_response("org/repo", url))
        assert result["issue_number"] == 42  # nosec
        assert result["html_url"] == url  # nosec
        assert result["repository"] == "org/repo"  # nosec


# ---------------------------------------------------------------------------
# create_github_issue — screenshot_paths integration
# ---------------------------------------------------------------------------


class TestCreateGithubIssueWithScreenshots:
    """Tests for create_github_issue when screenshot_paths is supplied."""

    @patch("discovery_agent.tools.github.upload_screenshot_to_github")
    @patch("discovery_agent.tools.github.httpx.post")
    @patch("discovery_agent.tools.github.github_app_auth.installation_token")
    def test_screenshot_url_embedded_in_body(
        self,
        mock_token: MagicMock,
        mock_post: MagicMock,
        mock_upload: MagicMock,
        mock_logger: MagicMock,
    ) -> None:
        mock_token.return_value = "ghs_app_token"
        attachment_url = (
            "https://xyz.supabase.co/storage/v1/object/public/screenshots/shot.png"
        )
        mock_upload.return_value = attachment_url
        issue_url = "https://github.com/org/repo/issues/1"
        mock_post.return_value = MagicMock(
            status_code=201,
            json=MagicMock(return_value={"html_url": issue_url}),
        )

        result = create_github_issue(
            owner="org",
            repo="repo",
            title="[Bug] Something broke",
            body="Bug body.",
            screenshot_paths=["/tmp/browser-media/browser/shot.png"],  # nosec
        )

        parsed = json.loads(result)
        assert parsed["issue_number"] == 1  # nosec
        assert parsed["html_url"] == issue_url  # nosec
        assert parsed["repository"] == "org/repo"  # nosec
        mock_upload.assert_called_once_with(
            "/tmp/browser-media/browser/shot.png",
            "org",
            "repo",  # nosec
        )
        _, kwargs = mock_post.call_args
        body_text = kwargs["json"]["body"]
        assert "![" in body_text
        assert attachment_url in body_text

    @patch("discovery_agent.tools.github.upload_screenshot_to_github")
    @patch("discovery_agent.tools.github.httpx.post")
    @patch("discovery_agent.tools.github.github_app_auth.installation_token")
    def test_upload_failure_falls_back_gracefully(
        self,
        mock_token: MagicMock,
        mock_post: MagicMock,
        mock_upload: MagicMock,
        mock_logger: MagicMock,
    ) -> None:
        mock_token.return_value = "ghs_app_token"
        mock_upload.return_value = (
            "Failed to upload screenshot to Supabase Storage: bucket not found"
        )
        issue_url = "https://github.com/org/repo/issues/2"
        mock_post.return_value = MagicMock(
            status_code=201,
            json=MagicMock(return_value={"html_url": issue_url}),
        )

        result = create_github_issue(
            owner="org",
            repo="repo",
            title="[Bug] Upload failure",
            screenshot_paths=["/tmp/browser-media/shot.png"],  # nosec
        )

        parsed = json.loads(result)
        assert parsed["issue_number"] == 2  # nosec
        _, kwargs = mock_post.call_args
        body_text = kwargs["json"]["body"]
        assert "upload failed" in body_text

    @patch("discovery_agent.tools.github.httpx.post")
    @patch("discovery_agent.tools.github.github_app_auth.installation_token")
    def test_no_screenshots_body_unchanged(
        self,
        mock_token: MagicMock,
        mock_post: MagicMock,
        mock_logger: MagicMock,
        monkeypatch,
    ) -> None:
        mock_token.return_value = "ghs_app_token"
        monkeypatch.setattr(
            gh_module.settings,
            "GITHUB_API_BASE_URL",
            "https://github.example/api/v3/",
        )
        monkeypatch.setattr(gh_module.settings, "GITHUB_API_VERSION", "2023-01-01")
        issue_url = "https://github.com/org/repo/issues/3"
        mock_post.return_value = MagicMock(
            status_code=201,
            json=MagicMock(return_value={"html_url": issue_url}),
        )

        original_body = "Just a plain bug body."
        result = create_github_issue(
            owner="org",
            repo="repo",
            title="[Bug] No screenshot",
            body=original_body,
            labels=["bug", "P1"],
            assignees=["octocat"],
        )

        parsed = json.loads(result)
        assert parsed["issue_number"] == 3  # nosec
        args, kwargs = mock_post.call_args
        assert args[0] == "https://github.example/api/v3/repos/org/repo/issues"  # nosec
        assert kwargs["headers"]["Authorization"] == "Bearer ghs_app_token"  # nosec
        assert kwargs["headers"]["X-GitHub-Api-Version"] == "2023-01-01"  # nosec
        body_text = kwargs["json"]["body"]
        assert body_text == original_body
        assert kwargs["json"]["labels"] == ["bug", "P1"]  # nosec
        assert kwargs["json"]["assignees"] == ["octocat"]  # nosec

    @patch("discovery_agent.tools.github.upload_screenshot_to_github")
    @patch("discovery_agent.tools.github.httpx.post")
    @patch("discovery_agent.tools.github.github_app_auth.installation_token")
    def test_multiple_screenshots_all_embedded(
        self,
        mock_token: MagicMock,
        mock_post: MagicMock,
        mock_upload: MagicMock,
        mock_logger: MagicMock,
    ) -> None:
        mock_token.return_value = "ghs_app_token"
        url1 = "https://xyz.supabase.co/storage/v1/object/public/screenshots/a.png"
        url2 = "https://xyz.supabase.co/storage/v1/object/public/screenshots/b.png"
        mock_upload.side_effect = [url1, url2]
        issue_url = "https://github.com/org/repo/issues/4"
        mock_post.return_value = MagicMock(
            status_code=201,
            json=MagicMock(return_value={"html_url": issue_url}),
        )

        result = create_github_issue(
            owner="org",
            repo="repo",
            title="[Bug] Two screenshots",
            screenshot_paths=[
                "/tmp/browser-media/a.png",  # nosec
                "/tmp/browser-media/b.png",  # nosec
            ],
        )

        parsed = json.loads(result)
        assert parsed["issue_number"] == 4  # nosec
        assert mock_upload.call_count == 2
        _, kwargs = mock_post.call_args
        body_text = kwargs["json"]["body"]
        assert url1 in body_text
        assert url2 in body_text


# ---------------------------------------------------------------------------
# _ensure_labels_exist — GitHub silently drops labels it doesn't already
# know about (see create_github_issue's own docstring); this pre-creates
# them so our deterministic "bug"/"priority:P2"/etc. labels actually land.
# ---------------------------------------------------------------------------


class TestEnsureLabelsExist:
    @patch("discovery_agent.tools.github.httpx.post")
    def test_creates_each_missing_label(
        self, mock_post: MagicMock, mock_logger: MagicMock
    ) -> None:
        mock_post.return_value = MagicMock(status_code=201)

        _ensure_labels_exist("org", "repo", "ghs_app_token", ["bug", "priority:P0"])

        assert mock_post.call_count == 2
        urls = [call.args[0] for call in mock_post.call_args_list]
        assert urls == ["https://api.github.com/repos/org/repo/labels"] * 2
        names = [call.kwargs["json"]["name"] for call in mock_post.call_args_list]
        assert names == ["bug", "priority:P0"]

    @patch("discovery_agent.tools.github.httpx.post")
    def test_already_exists_is_not_an_error(
        self, mock_post: MagicMock, mock_logger: MagicMock
    ) -> None:
        mock_post.return_value = MagicMock(status_code=422, text="already_exists")

        _ensure_labels_exist("org", "repo", "ghs_app_token", ["bug"])

        mock_logger.warning.assert_not_called()

    @patch("discovery_agent.tools.github.httpx.post")
    def test_failure_is_logged_and_swallowed_not_raised(
        self, mock_post: MagicMock, mock_logger: MagicMock
    ) -> None:
        mock_post.return_value = MagicMock(status_code=403, text="Forbidden")

        _ensure_labels_exist("org", "repo", "ghs_app_token", ["bug", "priority:P0"])

        assert mock_post.call_count == 2
        assert mock_logger.warning.call_count == 2

    @patch("discovery_agent.tools.github.httpx.post")
    @patch("discovery_agent.tools.github.github_app_auth.installation_token")
    def test_create_github_issue_precreates_labels_before_filing(
        self,
        mock_token: MagicMock,
        mock_post: MagicMock,
        mock_logger: MagicMock,
    ) -> None:
        mock_token.return_value = "ghs_app_token"
        mock_post.return_value = MagicMock(
            status_code=201,
            json=MagicMock(
                return_value={"html_url": "https://github.com/org/repo/issues/5"}
            ),
        )

        create_github_issue(
            owner="org",
            repo="repo",
            title="[Bug] Needs deterministic labels",
            labels=["bug", "priority:P0"],
        )

        assert mock_post.call_count == 3
        label_calls = mock_post.call_args_list[:2]
        assert all(
            call.args[0] == "https://api.github.com/repos/org/repo/labels"
            for call in label_calls
        )
        issue_call = mock_post.call_args_list[-1]
        assert issue_call.args[0] == "https://api.github.com/repos/org/repo/issues"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, None),
        ("", None),
        ("  ", None),
        ("example-user", ["example-user"]),
        ("example-user, octocat", ["example-user", "octocat"]),
        ('["example-user"]', ["example-user"]),
        ("['example-user']", ["example-user"]),
        (["example-user"], ["example-user"]),
        ([["example-user"]], ["example-user"]),
        ({"0": "example-user"}, ["example-user"]),
        ({"items": ["example-user"]}, ["example-user"]),
        ({"login": "example-user"}, ["example-user"]),
        (['["bug"]'], ["bug"]),
        ("[]", None),
    ],
)
def test_coerce_str_list(raw: object, expected: list[str] | None) -> None:
    assert _coerce_str_list(raw) == expected  # nosec


class TestCreateGithubIssueCoercesArrayArgs:
    @patch("discovery_agent.tools.github.httpx.post")
    @patch("discovery_agent.tools.github.github_app_auth.installation_token")
    def test_string_assignees_and_labels_sent_as_arrays(
        self,
        mock_token: MagicMock,
        mock_post: MagicMock,
        mock_logger: MagicMock,
    ) -> None:
        mock_token.return_value = "ghs_app_token"
        mock_post.return_value = MagicMock(
            status_code=201,
            json=MagicMock(
                return_value={"html_url": "https://github.com/org/repo/issues/9"}
            ),
        )

        result = create_github_issue(
            owner="org",
            repo="repo",
            title="Assign me",
            labels="bug",
            assignees="example-user",
        )

        parsed = json.loads(result)
        assert parsed["issue_number"] == 9  # nosec
        issue_call = mock_post.call_args_list[-1]
        payload = issue_call.kwargs["json"]
        assert payload["assignees"] == ["example-user"]  # nosec
        assert payload["labels"] == ["bug"]  # nosec


class TestAssignGithubIssue:
    @patch("discovery_agent.tools.github.httpx.post")
    @patch("discovery_agent.tools.github.github_app_auth.installation_token")
    def test_posts_assignees_and_labels(
        self,
        mock_token: MagicMock,
        mock_post: MagicMock,
        mock_logger: MagicMock,
    ) -> None:
        mock_token.return_value = "ghs_app_token"
        mock_post.return_value = MagicMock(
            status_code=201,
            json=MagicMock(
                return_value={
                    "html_url": "https://github.com/org/repo/issues/1352",
                    "number": 1352,
                }
            ),
        )

        result = assign_github_issue(
            owner="org",
            repo="repo",
            issue_number=1352,
            assignees="example-user",
            labels="bug",
        )

        parsed = json.loads(result)
        assert parsed["issue_number"] == 1352  # nosec
        assert parsed["assignees"] == ["example-user"]  # nosec
        assert parsed["labels"] == ["bug"]  # nosec
        urls = [call.args[0] for call in mock_post.call_args_list]
        assert "https://api.github.com/repos/org/repo/issues/1352/assignees" in urls  # nosec
        assert "https://api.github.com/repos/org/repo/issues/1352/labels" in urls  # nosec
        assignee_call = next(
            call
            for call in mock_post.call_args_list
            if call.args[0].endswith("/assignees")
        )
        assert assignee_call.kwargs["json"]["assignees"] == ["example-user"]  # nosec

    def test_rejects_missing_assignees_and_labels(self) -> None:
        result = assign_github_issue("org", "repo", 1)
        assert result.startswith("Failed to assign issue")  # nosec

    def test_rejects_invalid_issue_number(self) -> None:
        result = assign_github_issue("org", "repo", 0, assignees="octocat")
        assert "positive integer" in result  # nosec


# ---------------------------------------------------------------------------
# list_github_labels / create_github_label — explicit agent-facing label
# management, distinct from the best-effort pre-create above.
# ---------------------------------------------------------------------------


class TestListGithubLabels:
    def test_lists_labels_via_rest_api(self, monkeypatch) -> None:
        monkeypatch.setattr(
            gh_module.github_app_auth, "installation_token", lambda owner: "app-token"
        )
        calls: list[dict] = []

        class _Response:
            status_code = 200
            text = "ok"

            def json(self) -> list[dict]:
                return [
                    {"name": "bug", "color": "d73a4a", "description": None},
                    {
                        "name": "product:your-app.com",
                        "color": "ededed",
                        "description": "your-app.com surface",
                    },
                ]

        def fake_get(url, **kwargs):
            calls.append({"url": url, **kwargs})
            return _Response()

        monkeypatch.setattr(gh_module.httpx, "get", fake_get)

        result = json.loads(list_github_labels("org", "repo"))

        assert calls[0]["url"] == "https://api.github.com/repos/org/repo/labels"
        assert calls[0]["headers"]["Authorization"] == "Bearer app-token"
        assert result == [
            {"name": "bug", "color": "d73a4a", "description": ""},
            {
                "name": "product:your-app.com",
                "color": "ededed",
                "description": "your-app.com surface",
            },
        ]

    def test_rejects_missing_owner_or_repo(self) -> None:
        assert list_github_labels("", "repo").startswith("Failed to list labels")
        assert list_github_labels("org", "").startswith("Failed to list labels")

    def test_reports_http_failure(self, monkeypatch) -> None:
        monkeypatch.setattr(
            gh_module.github_app_auth, "installation_token", lambda owner: "app-token"
        )

        class _Response:
            status_code = 404
            text = "Not Found"

        monkeypatch.setattr(gh_module.httpx, "get", lambda url, **kwargs: _Response())

        result = list_github_labels("org", "repo")
        assert result.startswith("Failed to list labels")
        assert "HTTP 404" in result


class TestCreateGithubLabel:
    def test_creates_new_label(self, monkeypatch) -> None:
        monkeypatch.setattr(
            gh_module.github_app_auth, "installation_token", lambda owner: "app-token"
        )
        calls: list[dict] = []

        class _Response:
            status_code = 201
            text = "ok"

        def fake_post(url, **kwargs):
            calls.append({"url": url, **kwargs})
            return _Response()

        monkeypatch.setattr(gh_module.httpx, "post", fake_post)

        result = json.loads(
            create_github_label(
                "org",
                "repo",
                "product:your-app.com",
                color="ededed",
                description="site",
            )
        )

        assert calls[0]["url"] == "https://api.github.com/repos/org/repo/labels"
        assert calls[0]["json"] == {
            "name": "product:your-app.com",
            "color": "ededed",
            "description": "site",
        }
        assert result == {"name": "product:your-app.com", "created": True}

    def test_already_existing_label_is_success_not_error(self, monkeypatch) -> None:
        monkeypatch.setattr(
            gh_module.github_app_auth, "installation_token", lambda owner: "app-token"
        )

        class _Response:
            status_code = 422
            text = "already_exists"

        monkeypatch.setattr(gh_module.httpx, "post", lambda url, **kwargs: _Response())

        result = json.loads(create_github_label("org", "repo", "bug"))
        assert result == {"name": "bug", "created": False}

    def test_rejects_missing_owner_repo_or_name(self) -> None:
        assert create_github_label("", "repo", "bug").startswith(
            "Failed to create label"
        )
        assert create_github_label("org", "repo", "  ").startswith(
            "Failed to create label"
        )

    def test_reports_http_failure(self, monkeypatch) -> None:
        monkeypatch.setattr(
            gh_module.github_app_auth, "installation_token", lambda owner: "app-token"
        )

        class _Response:
            status_code = 403
            text = "Forbidden"

        monkeypatch.setattr(gh_module.httpx, "post", lambda url, **kwargs: _Response())

        result = create_github_label("org", "repo", "bug")
        assert result.startswith("Failed to create label")
        assert "HTTP 403" in result
