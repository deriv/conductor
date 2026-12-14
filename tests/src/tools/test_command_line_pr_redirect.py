"""Tests for gh pr create/edit → GitHub write-tool redirects."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

from src.tools.command_line_allowed_paths import create_run_command_with_pr_redirect
from tests.conftest import drive_async


def test_gh_pr_create_without_base_resolves_default_branch() -> None:
    create_pr = MagicMock(return_value="Pull request created successfully #1")
    run_command = drive_async(create_run_command_with_pr_redirect(create_pr))

    with patch(
        "src.tools.command_line_allowed_paths.run_command",
        return_value="",
    ):
        result = run_command(
            [
                "gh",
                "pr",
                "create",
                "--repo",
                "owner/repo",
                "--head",
                "fix/1-topic",
                "--title",
                "Fix topic",
                "--body",
                "Closes #1",
            ]
        )

    assert "Pull request created successfully" in result  # nosec
    create_pr.assert_called_once_with(
        repository="owner/repo",
        base="",
        head="fix/1-topic",
        title="Fix topic",
        body="Closes #1",
    )


def test_gh_pr_edit_redirects_to_update_pull_request_description() -> None:
    create_pr = MagicMock()
    update_pr = MagicMock(
        return_value="Pull request description updated successfully #85"
    )
    run_command = drive_async(create_run_command_with_pr_redirect(create_pr, update_pr))

    with patch(
        "src.tools.command_line_allowed_paths.run_command",
        return_value="",
    ) as raw_run:
        result = run_command(
            [
                "gh",
                "pr",
                "edit",
                "85",
                "--repo",
                "owner/repo",
                "--body",
                "## Summary\n- Fixed path allowlist",
            ]
        )

    assert "Pull request description updated successfully #85" in result  # nosec
    update_pr.assert_called_once_with(
        repository="owner/repo",
        pr_number=85,
        body="## Summary\n- Fixed path allowlist",
    )
    create_pr.assert_not_called()
    raw_run.assert_not_called()


def test_gh_pr_edit_parses_pull_request_url() -> None:
    update_pr = MagicMock(
        return_value="Pull request description updated successfully #85"
    )
    run_command = drive_async(
        create_run_command_with_pr_redirect(MagicMock(), update_pr)
    )

    result = run_command(
        [
            "gh",
            "pr",
            "edit",
            "https://github.com/owner/repo/pull/85",
            "--body",
            "Updated body",
        ]
    )

    assert "updated successfully" in result  # nosec
    update_pr.assert_called_once_with(
        repository="owner/repo",
        pr_number=85,
        body="Updated body",
    )


def test_gh_pr_edit_without_update_fn_returns_guidance() -> None:
    run_command = drive_async(create_run_command_with_pr_redirect(MagicMock()))

    with patch(
        "src.tools.command_line_allowed_paths.run_command",
        return_value="",
    ) as raw_run:
        result = run_command(
            ["gh", "pr", "edit", "85", "--repo", "owner/repo", "--body", "x"]
        )

    assert "update_pull_request_description" in result  # nosec
    raw_run.assert_not_called()
