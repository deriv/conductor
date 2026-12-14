"""Regression tests for strict reviewer command validation."""

from unittest.mock import patch

import pytest

from src.utils import command_line_strict as cl


def test_git_clone_with_depth_and_destination_validates_repo_url() -> None:
    command = [
        "git",
        "clone",
        "--depth",
        "1",
        "https://github.com/your-org/example-service.git",
        "/workspace/exec/test-session/pr_177_x/example-service",
    ]

    with (
        patch.object(cl, "validate_github_organization", return_value=True),
        patch.object(cl, "_validate_url", return_value=True) as mock_validate_url,
    ):
        assert cl.is_command_safe(command) is True  # nosec

    # The repo URL is validated (now by both the shared remote-URL guard
    # and the clone-specific check); the destination path is not.
    validated = {call.args[0] for call in mock_validate_url.call_args_list}
    assert validated == {"https://github.com/your-org/example-service.git"}


@pytest.mark.parametrize(
    "command",
    [
        ["git", "config", "--unset", "http.https://github.com/.extraheader"],
        ["git", "config", "CONDUCTOR_GITHUB_APP_ID"],
    ],
)
def test_git_config_blocks_hub_ci_auth_breakers(command: list[str]) -> None:
    assert cl.is_command_safe(command) is False  # nosec


def test_git_config_allows_valid_read() -> None:
    assert cl.is_command_safe(["git", "config", "core.sshCommand"]) is True  # nosec


def test_file_relative_path_resolves_against_working_directory(tmp_path) -> None:
    """Hub CI clones live under the session workspace, not the hub repo cwd."""
    from src.utils import session_workspace as sw

    ws = tmp_path / "exec" / "sess"
    repo = ws / "home-app"
    target = repo / "src" / "features" / "SignupCountryForm.tsx"
    target.parent.mkdir(parents=True)
    target.write_text("x")
    token = sw._session_ctx.set(("sess", str(ws)))
    try:
        assert (
            cl.is_command_safe(
                ["file", "src/features/SignupCountryForm.tsx"],
                working_directory=str(repo),
            )
            is True
        )
        assert (
            cl.is_command_safe(["file", "src/features/SignupCountryForm.tsx"]) is False
        )
    finally:
        sw._session_ctx.reset(token)


def test_find_and_grep_filesystem_root_rejected() -> None:
    assert (
        cl.is_command_safe(
            ["find", "/", "-iname", "*design-system-components*", "-maxdepth", "6"]
        )
        is False
    )
    assert cl.is_command_safe(["grep", "-rn", "country-menu", "/"]) is False
