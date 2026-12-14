"""Tests for code_executor/github_org.py org resolution."""

from code_executor import github_org


def test_resolves_org_from_gh_repo_flag() -> None:
    command = ["gh", "pr", "create", "--repo", "your-org/conductor"]
    assert github_org.resolve_org(command, cwd=None) == "your-org"  # nosec


def test_resolves_org_from_gh_repo_clone_slug() -> None:
    command = ["gh", "repo", "clone", "your-org/conductor"]
    assert github_org.resolve_org(command, cwd=None) == "your-org"  # nosec


def test_resolves_org_from_git_clone_https_url() -> None:
    command = ["git", "clone", "https://github.com/your-org/business-rules.git"]
    assert github_org.resolve_org(command, cwd=None) == "your-org"  # nosec


def test_resolves_org_from_git_clone_ssh_url() -> None:
    command = [
        "git",
        "clone",
        "git@github.com:second-org/example-repo.git",
    ]
    assert github_org.resolve_org(command, cwd=None) == "second-org"  # nosec


def test_resolves_org_from_gh_search_owner_flag() -> None:
    command = [
        "gh",
        "search",
        "repos",
        "conductor",
        "--limit",
        "10",
        "--owner",
        "your-org",
    ]
    assert github_org.resolve_org(command, cwd=None) == "your-org"  # nosec


def test_ignores_gh_owner_flag_with_repo_slug() -> None:
    command = ["gh", "search", "repos", "foo", "--owner", "your-org/bad"]
    assert github_org.resolve_org(command, cwd=None) is None  # nosec


def test_ignores_unrelated_commands() -> None:
    assert github_org.resolve_org(["npm", "install"], cwd=None) is None  # nosec


def test_resolves_org_from_gh_project_owner_flag() -> None:
    command = ["gh", "project", "list", "--owner", "your-org", "-L", "30"]
    assert github_org.resolve_org(command, cwd=None) == "your-org"  # nosec


def test_resolves_org_from_github_target_org_env_hint() -> None:
    command = [
        "gh",
        "project",
        "item-edit",
        "--id",
        "ITEM",
        "--project-id",
        "PROJ",
    ]
    assert (
        github_org.resolve_org(
            command,
            cwd=None,
            env_hint={"GITHUB_TARGET_ORG": "your-org"},
        )
        == "your-org"
    )  # nosec


def test_git_push_falls_back_to_origin_remote(tmp_path, monkeypatch) -> None:
    def _fake_run(command, cwd, capture_output, text, timeout, check):  # noqa: ANN001
        assert command == ["git", "remote", "get-url", "origin"]  # nosec
        assert cwd == str(tmp_path)  # nosec

        class _Result:
            returncode = 0
            stdout = "https://github.com/your-org/e2e-your-app.git\n"

        return _Result()

    monkeypatch.setattr(github_org.subprocess, "run", _fake_run)

    command = ["git", "push", "--set-upstream", "origin", "feature/x"]
    assert github_org.resolve_org(command, cwd=str(tmp_path)) == "your-org"  # nosec


def test_commit_message_with_slash_is_not_mistaken_for_a_repo() -> None:
    """A `/` in an unrelated positional arg (e.g. a commit message) must not
    be treated as an owner/repo slug — only URL/`--repo` values count."""
    command = ["git", "commit", "-m", "fix: a/b split logic"]
    assert github_org.resolve_org(command, cwd=None) is None  # nosec
