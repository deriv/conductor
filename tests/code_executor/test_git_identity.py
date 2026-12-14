"""Tests for git commit identity via global config in a writable HOME."""

import os
import subprocess
from pathlib import Path

from fastapi.testclient import TestClient

from code_executor import main

# The executor fails closed on an unset secret (security review 2026-11-19), so
# these tests configure a real one and authenticate like any other caller.
_TEST_SECRET = "test-executor-secret"  # nosec B105 - test fixture, not a credential


def _reset_own_env(monkeypatch, **env: str) -> None:
    """Rebuild _OWN_ENV from os.environ plus explicit overrides."""
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(main, "_OWN_ENV", dict(os.environ))


def test_configure_git_user_writes_global_config(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(main, "_WORKSPACE_PATH", str(tmp_path))
    monkeypatch.setattr(main.settings, "GITHUB_USERNAME", "test-bot")
    monkeypatch.setattr(main.settings, "GIT_USER_EMAIL", "bot@example.com")
    # conftest redirects GIT_CONFIG_GLOBAL; this test checks the HOME-based file
    # in tmp_path, so drop the override here.
    monkeypatch.delenv("GIT_CONFIG_GLOBAL", raising=False)
    _reset_own_env(monkeypatch, HOME="/definitely-not-writable-home")
    main._ensure_git_home()
    main._configure_git_user()

    gitconfig = tmp_path / ".git-home" / ".gitconfig"
    assert gitconfig.is_file()  # nosec
    text = gitconfig.read_text(encoding="utf-8")
    assert "name = test-bot" in text  # nosec
    assert "email = bot@example.com" in text  # nosec


def test_configure_git_user_skips_when_unconfigured(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(main, "_WORKSPACE_PATH", str(tmp_path))
    monkeypatch.setattr(main.settings, "GITHUB_USERNAME", "")
    monkeypatch.setattr(main.settings, "GIT_USER_EMAIL", "")
    _reset_own_env(monkeypatch, HOME="/definitely-not-writable-home")
    main._ensure_git_home()
    main._configure_git_user()

    assert not (tmp_path / ".git-home" / ".gitconfig").exists()  # nosec


def test_git_commit_succeeds_with_redirected_home(tmp_path: Path, monkeypatch) -> None:
    """Commit must work when the process HOME is unwritable."""
    monkeypatch.setattr(main, "_WORKSPACE_PATH", str(tmp_path))
    monkeypatch.setattr(main, "_SECRET", _TEST_SECRET)
    monkeypatch.setattr(main.settings, "GITHUB_USERNAME", "test-bot")
    monkeypatch.setattr(main.settings, "GIT_USER_EMAIL", "bot@example.com")
    _reset_own_env(monkeypatch, HOME="/definitely-not-writable-home")
    main._ensure_git_home()
    main._configure_git_user()

    client = TestClient(main.app, headers={"X-Executor-Secret": _TEST_SECRET})
    session = "git-commit-test"
    ws = main._workspace_root(session)
    repo = Path(ws) / "repo"
    repo.mkdir(parents=True)

    for command in (
        ["git", "init"],
        ["git", "add", "."],
        ["git", "commit", "-m", "init"],
    ):
        if command[1] == "add":
            (repo / "README.md").write_text("hello\n", encoding="utf-8")
        response = client.post(
            "/execute",
            json={
                "session_name": session,
                "command": command,
                "working_directory": str(repo),
            },
        )
        assert response.status_code == 200  # nosec
        body = response.json()
        assert body["exit_code"] == 0, body["stderr"]  # nosec

    show = subprocess.run(  # nosec
        ["git", "log", "-1", "--format=%an <%ae>"],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
        env={
            **os.environ,
            "GIT_DIR": str(repo / ".git"),
            "GIT_WORK_TREE": str(repo),
        },
    )
    assert show.stdout.strip() == "test-bot <bot@example.com>"  # nosec
