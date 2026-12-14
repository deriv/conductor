"""Regression tests for repository-scoped command working directories."""

from src.tools.command_line_cwd import repository_working_directory_error


def test_git_status_requires_repository_working_directory() -> None:
    error = repository_working_directory_error(["git", "status"], None)

    assert error is not None  # nosec B101
    assert "requires working_directory" in error  # nosec B101
    assert "clone_repository" in error  # nosec B101


def test_repo_git_command_allows_explicit_working_directory() -> None:
    assert (  # nosec B101
        repository_working_directory_error(
            ["git", "status"], "/workspace/exec/session/home-app"
        )
        is None
    )


def test_non_repository_git_commands_do_not_require_working_directory() -> None:
    for command in (
        ["git", "clone", "https://github.com/example/repo.git"],
        ["git", "ls-remote", "https://github.com/example/repo.git"],
        ["git", "config", "--global", "user.name"],
        ["git", "version"],
    ):
        assert repository_working_directory_error(command, None) is None  # nosec B101


def test_git_dash_c_counts_as_explicit_repository_directory() -> None:
    assert (  # nosec B101
        repository_working_directory_error(
            ["git", "-C", "/workspace/exec/session/home-app", "status"], None
        )
        is None
    )


def test_non_git_command_does_not_require_working_directory() -> None:
    assert repository_working_directory_error(["ls"], None) is None  # nosec B101
