"""Tests for the code-executor's GitHub App token injection in `_github_auth_env`."""

from code_executor import github_app_auth, main

# The executor fails closed on an unset secret (security review 2026-11-19), so
# these tests configure a real one and authenticate like any other caller.
_TEST_SECRET = "test-executor-secret"  # nosec B105 - test fixture, not a credential


def test_no_env_injected_when_org_not_resolved(monkeypatch) -> None:
    monkeypatch.setattr(github_app_auth, "is_configured", lambda: False)
    assert main._github_auth_env(["git", "push"], "/tmp") == {}  # nosec


def test_no_env_injected_for_non_git_gh_commands(monkeypatch) -> None:
    monkeypatch.setattr(github_app_auth, "is_configured", lambda: True)
    assert main._github_auth_env(["npm", "install"], "/tmp") == {}  # nosec


def test_app_required_when_org_is_resolved(monkeypatch) -> None:
    monkeypatch.setattr(github_app_auth, "is_configured", lambda: False)
    monkeypatch.setattr(
        main.github_org,
        "resolve_org",
        lambda command, cwd, env_hint=None: "your-org",
    )

    try:
        main._github_auth_env(["gh", "pr", "create", "--repo", "your-org/x"], "/tmp")
    except github_app_auth.GitHubAppAuthError as exc:
        assert "GitHub App is required" in str(exc)  # nosec
    else:
        raise AssertionError("Expected GitHubAppAuthError")


def test_gh_command_gets_minted_token_env(monkeypatch) -> None:
    monkeypatch.setattr(github_app_auth, "is_configured", lambda: True)
    monkeypatch.setattr(
        main.github_org,
        "resolve_org",
        lambda command, cwd, env_hint=None: "your-org",
    )
    monkeypatch.setattr(
        github_app_auth, "mint_installation_token", lambda org: "ghs_minted_token"
    )

    env = main._github_auth_env(["gh", "pr", "create", "--repo", "your-org/x"], "/tmp")

    assert env == {"GH_TOKEN": "ghs_minted_token", "GITHUB_TOKEN": "ghs_minted_token"}  # nosec


def test_gh_project_list_gets_app_token(monkeypatch) -> None:
    monkeypatch.setattr(github_app_auth, "is_configured", lambda: True)
    monkeypatch.setattr(
        github_app_auth, "mint_installation_token", lambda org: "ghs_minted_token"
    )

    env = main._github_auth_env(
        ["gh", "project", "list", "--owner", "your-org"],
        "/tmp",
    )

    assert env == {"GH_TOKEN": "ghs_minted_token", "GITHUB_TOKEN": "ghs_minted_token"}  # nosec


def test_gh_project_list_prefers_app_token_over_project_pat(monkeypatch) -> None:
    """Multi-user path: App installation token wins when the App is configured."""
    monkeypatch.setattr(github_app_auth, "is_configured", lambda: True)
    monkeypatch.setattr(
        main, "_OWN_ENV", {"GITHUB_PROJECT_ACCESS_TOKEN": "ghp_project_pat"}
    )
    monkeypatch.setattr(
        github_app_auth, "mint_installation_token", lambda org: "ghs_minted_token"
    )

    env = main._github_auth_env(
        ["gh", "project", "view", "16", "--owner", "your-org"],
        "/tmp",
    )

    assert env == {"GH_TOKEN": "ghs_minted_token", "GITHUB_TOKEN": "ghs_minted_token"}  # nosec


def test_gh_project_list_uses_project_pat_when_app_not_configured(monkeypatch) -> None:
    monkeypatch.setattr(github_app_auth, "is_configured", lambda: False)
    monkeypatch.setattr(
        main, "_OWN_ENV", {"GITHUB_PROJECT_ACCESS_TOKEN": "ghp_project_pat"}
    )

    env = main._github_auth_env(
        ["gh", "project", "list", "--owner", "your-org"],
        "/tmp",
    )

    assert env == {"GH_TOKEN": "ghp_project_pat", "GITHUB_TOKEN": "ghp_project_pat"}  # nosec


def test_gh_project_item_edit_gets_app_token_from_target_org_hint(monkeypatch) -> None:
    monkeypatch.setattr(github_app_auth, "is_configured", lambda: True)
    monkeypatch.setattr(
        github_app_auth, "mint_installation_token", lambda org: "ghs_minted_token"
    )

    env = main._github_auth_env(
        ["gh", "project", "item-edit", "--id", "X", "--project-id", "Y"],
        "/tmp",
        {"GITHUB_TARGET_ORG": "your-org"},
    )

    assert env == {"GH_TOKEN": "ghs_minted_token", "GITHUB_TOKEN": "ghs_minted_token"}  # nosec


def test_git_command_also_gets_askpass_env(monkeypatch) -> None:
    monkeypatch.setattr(github_app_auth, "is_configured", lambda: True)
    monkeypatch.setattr(
        main.github_org,
        "resolve_org",
        lambda command, cwd, env_hint=None: "your-org",
    )
    monkeypatch.setattr(
        github_app_auth, "mint_installation_token", lambda org: "ghs_minted_token"
    )

    env = main._github_auth_env(["git", "push", "origin", "feature/x"], "/tmp")

    assert env["GH_TOKEN"] == "ghs_minted_token"  # nosec
    assert env["GIT_ASKPASS"] == main._GIT_ASKPASS_PATH  # nosec
    assert env["GIT_ASKPASS_TOKEN"] == "ghs_minted_token"  # nosec
    assert env["GIT_TERMINAL_PROMPT"] == "0"  # nosec


def test_mint_failure_is_raised_not_swallowed(monkeypatch) -> None:
    monkeypatch.setattr(github_app_auth, "is_configured", lambda: True)
    monkeypatch.setattr(
        main.github_org,
        "resolve_org",
        lambda command, cwd, env_hint=None: "your-org",
    )

    def _raise(org):  # noqa: ANN001
        raise github_app_auth.GitHubAppAuthError("no installation")

    monkeypatch.setattr(github_app_auth, "mint_installation_token", _raise)

    try:
        main._github_auth_env(["git", "clone", "x"], "/tmp")
    except github_app_auth.GitHubAppAuthError as exc:
        assert "Failed to mint GitHub App installation token" in str(exc)  # nosec
    else:
        raise AssertionError("Expected GitHubAppAuthError")


def test_legacy_github_auth_is_stripped_for_git_gh(monkeypatch) -> None:
    monkeypatch.setattr(
        main,
        "_OWN_ENV",
        {
            "PATH": "/usr/bin",
            "GH_TOKEN": "dead-pat",
            "GITHUB_TOKEN": "dead-token",
            "GIT_SSH_COMMAND": "ssh -i /old/key",
            "SSH_AUTH_SOCK": "/tmp/agent.sock",
        },
    )

    env = main._executor_env(
        ["gh", "pr", "create"],
        {"GH_TOKEN": "caller-pat", "GIT_ASKPASS_TOKEN": "caller-token"},
    )

    assert env == {"PATH": "/usr/bin"}  # nosec


def test_execute_reports_app_mint_failure_without_running_command(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(main, "_WORKSPACE_PATH", str(tmp_path))
    monkeypatch.setattr(main, "_SECRET", _TEST_SECRET)
    monkeypatch.setattr(github_app_auth, "is_configured", lambda: True)
    monkeypatch.setattr(
        main.github_org,
        "resolve_org",
        lambda command, cwd, env_hint=None: "your-org",
    )

    def _raise(org):  # noqa: ANN001
        raise github_app_auth.GitHubAppAuthError("no installation")

    monkeypatch.setattr(github_app_auth, "mint_installation_token", _raise)

    from fastapi.testclient import TestClient

    response = TestClient(main.app, headers={"X-Executor-Secret": _TEST_SECRET}).post(
        "/execute",
        json={"session_name": "test-session", "command": ["gh", "pr", "list"]},
    )

    assert response.status_code == 200  # nosec
    body = response.json()
    assert body["exit_code"] == 128  # nosec
    assert "Failed to mint GitHub App installation token" in body["stderr"]  # nosec
