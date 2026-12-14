"""Tests for gh project ADK tools."""

from __future__ import annotations

import json
from contextlib import contextmanager
from unittest.mock import patch

import pytest

import src.tools.gh_project as gh_project
import src.utils.command_line_allowed_paths as cl
from src.tools.authz import AgentAuthorizationError


@contextmanager
def _auth_context(access_level: str):
    from slack_orchestrator.callbacks.authorization_callback import _auth_context_var

    token = _auth_context_var.set({"access_level": access_level})
    try:
        yield
    finally:
        _auth_context_var.reset(token)


@pytest.fixture(autouse=True)
def _allow_owner() -> None:
    with patch.object(
        gh_project,
        "validate_github_organization",
        return_value=True,
    ):
        yield


@pytest.fixture
def mock_run_command() -> patch:
    with patch.object(gh_project, "run_command", return_value='{"ok": true}') as mock:
        yield mock


def test_gh_project_list_builds_argv(mock_run_command: patch) -> None:
    with _auth_context("read"):
        gh_project.gh_project_list("my-org", limit=10, closed=True)
    mock_run_command.assert_called_once_with(
        [
            "gh",
            "project",
            "list",
            "--owner",
            "my-org",
            "-L",
            "10",
            "--closed",
            "--format",
            "json",
        ]
    )


def test_gh_project_list_appends_hint_when_empty(mock_run_command: patch) -> None:
    mock_run_command.return_value = '{"projects":[],"totalCount":0}'
    with _auth_context("read"):
        result = gh_project.gh_project_list("your-org")
    assert "0 project boards" in result
    assert "Organization → Projects" in result or "Projects" in result


def test_gh_project_item_list_pages_with_offset(mock_run_command: patch) -> None:
    items = [{"id": f"i{i}"} for i in range(5)]
    mock_run_command.return_value = json.dumps({"items": items, "totalCount": 120})
    with _auth_context("read"):
        result = gh_project.gh_project_item_list("my-org", 16, limit=2, offset=2)
    mock_run_command.assert_called_once_with(
        [
            "gh",
            "project",
            "item-list",
            "16",
            "--owner",
            "my-org",
            "-L",
            "4",
            "--format",
            "json",
        ]
    )
    data = json.loads(result)
    assert data["items"] == [{"id": "i2"}, {"id": "i3"}]
    assert data["totalCount"] == 120
    assert data["offset"] == 2
    assert data["returned"] == 2
    assert data["next_offset"] == 4
    assert data["has_more"] is True


def test_gh_project_item_list_rejects_bad_offset() -> None:
    with _auth_context("read"):
        result = gh_project.gh_project_item_list("my-org", 16, limit=1, offset=-1)
    assert result.startswith("Error:")


def test_gh_project_item_list_passes_query(mock_run_command: patch) -> None:
    mock_run_command.return_value = json.dumps({"items": [], "totalCount": 0})
    with _auth_context("read"):
        gh_project.gh_project_item_list(
            "my-org",
            16,
            limit=10,
            offset=0,
            query="assignee:monalisa",
        )
    mock_run_command.assert_called_once_with(
        [
            "gh",
            "project",
            "item-list",
            "16",
            "--owner",
            "my-org",
            "-L",
            "10",
            "--query",
            "assignee:monalisa",
            "--format",
            "json",
        ]
    )


def test_gh_project_item_list_omits_blank_query(mock_run_command: patch) -> None:
    mock_run_command.return_value = json.dumps({"items": [], "totalCount": 0})
    with _auth_context("read"):
        gh_project.gh_project_item_list("my-org", 16, limit=5, query="  ")
    args = mock_run_command.call_args[0][0]
    assert "--query" not in args


def test_gh_project_item_list_rejects_long_query() -> None:
    with _auth_context("read"):
        result = gh_project.gh_project_item_list("my-org", 16, limit=1, query="x" * 257)
    assert result.startswith("Error:")
    assert "256" in result


def test_gh_project_view_builds_argv(mock_run_command: patch) -> None:
    with _auth_context("read"):
        gh_project.gh_project_view("my-org", 42)
    mock_run_command.assert_called_once_with(
        ["gh", "project", "view", "42", "--owner", "my-org", "--format", "json"]
    )


def test_gh_project_item_add_builds_argv(mock_run_command: patch) -> None:
    url = "https://github.com/my-org/repo/issues/1"
    with _auth_context("write"):
        gh_project.gh_project_item_add("my-org", 3, url)
    mock_run_command.assert_called_once_with(
        [
            "gh",
            "project",
            "item-add",
            "3",
            "--owner",
            "my-org",
            "--url",
            url,
            "--format",
            "json",
        ]
    )


def test_gh_pr_status_builds_argv(mock_run_command: patch) -> None:
    url = "https://github.com/my-org/repo/pull/42"
    with _auth_context("read"):
        gh_project.gh_pr_status(url)
    mock_run_command.assert_called_once_with(
        [
            "gh",
            "pr",
            "view",
            url,
            "--json",
            "state,isDraft,mergedAt,title,url",
        ]
    )


def test_gh_pr_status_rejects_issue_url(mock_run_command: patch) -> None:
    with _auth_context("read"):
        result = gh_project.gh_pr_status("https://github.com/my-org/repo/issues/1")
    assert result.startswith("Error:")
    mock_run_command.assert_not_called()


def test_gh_pr_view_builds_argv(mock_run_command: patch) -> None:
    with _auth_context("read"):
        gh_project.gh_pr_view("my-org/repo", 42)
    mock_run_command.assert_called_once_with(
        [
            "gh",
            "pr",
            "view",
            "42",
            "--repo",
            "my-org/repo",
            "--json",
            gh_project._PR_VIEW_JSON_FIELDS,
        ]
    )


def test_gh_pr_view_rejects_bad_pr_number(mock_run_command: patch) -> None:
    with _auth_context("read"):
        result = gh_project.gh_pr_view("my-org/repo", 0)
    assert result.startswith("Error:")
    mock_run_command.assert_not_called()


def test_gh_pr_list_builds_argv(mock_run_command: patch) -> None:
    with _auth_context("read"):
        gh_project.gh_pr_list("my-org/repo", limit=10, state="closed")
    mock_run_command.assert_called_once_with(
        [
            "gh",
            "pr",
            "list",
            "--repo",
            "my-org/repo",
            "-L",
            "10",
            "--state",
            "closed",
            "--json",
            gh_project._PR_LIST_JSON_FIELDS,
        ]
    )


def test_gh_pr_list_rejects_invalid_state(mock_run_command: patch) -> None:
    with _auth_context("read"):
        result = gh_project.gh_pr_list("my-org/repo", state="nope")
    assert result.startswith("Error:")
    mock_run_command.assert_not_called()


def test_gh_pr_list_allowed_by_command_policy() -> None:
    assert (
        cl.is_command_safe(
            [
                "gh",
                "pr",
                "list",
                "--repo",
                "my-org/repo",
                "-L",
                "10",
                "--state",
                "closed",
                "--json",
                "number,title",
            ]
        )
        is True
    )  # nosec


def test_gh_pr_create_delegates_to_rest(mock_run_command: patch) -> None:
    with (
        _auth_context("write"),
        patch.object(
            gh_project,
            "_create_pull_request",
            return_value="Pull request created successfully #1: https://x",
        ) as mock_create,
    ):
        result = gh_project.gh_pr_create(
            "my-org/repo",
            base="main",
            head="feat/x",
            title="Add x",
            body="Body",
        )
    assert "Pull request created successfully #1" in result
    mock_create.assert_called_once_with(
        repository="my-org/repo",
        base="main",
        head="feat/x",
        title="Add x",
        body="Body",
    )
    mock_run_command.assert_not_called()


def test_gh_pr_close_delegates_to_rest(mock_run_command: patch) -> None:
    with (
        _auth_context("write"),
        patch.object(
            gh_project,
            "_close_pull_request",
            return_value="Pull request closed successfully #42: https://x",
        ) as mock_close,
    ):
        result = gh_project.gh_pr_close("my-org/repo", 42)
    assert "Pull request closed successfully #42" in result
    mock_close.assert_called_once_with(repository="my-org/repo", pr_number=42)
    mock_run_command.assert_not_called()


def test_gh_pr_link_issue_delegates_to_rest(mock_run_command: patch) -> None:
    with (
        _auth_context("write"),
        patch.object(
            gh_project,
            "_link_pull_request_to_issue",
            return_value='Pull request #42 linked to my-org/repo#12 via "Closes #12": https://x',
        ) as mock_link,
    ):
        result = gh_project.gh_pr_link_issue("my-org/repo", 42, 12)
    assert "linked to my-org/repo#12" in result
    mock_link.assert_called_once_with(
        repository="my-org/repo",
        pr_number=42,
        issue_number=12,
        issue_repository="my-org/repo",
    )
    mock_run_command.assert_not_called()


def test_gh_pr_update_description_delegates_to_rest(mock_run_command: patch) -> None:
    with (
        _auth_context("write"),
        patch.object(
            gh_project,
            "_update_pull_request_description",
            return_value="Pull request description updated successfully #42: https://x",
        ) as mock_update,
    ):
        result = gh_project.gh_pr_update_description(
            "my-org/repo",
            42,
            "Updated body",
        )
    assert "description updated successfully #42" in result
    mock_update.assert_called_once_with(
        repository="my-org/repo",
        pr_number=42,
        body="Updated body",
    )
    mock_run_command.assert_not_called()


def test_gh_pr_comment_builds_argv(mock_run_command: patch) -> None:
    with _auth_context("write"):
        result = gh_project.gh_pr_comment("my-org/repo", 42, "Looks good")
    assert result == "Comment added successfully to PR #42"
    mock_run_command.assert_called_once_with(
        [
            "gh",
            "pr",
            "comment",
            "42",
            "--repo",
            "my-org/repo",
            "--body",
            "Looks good",
        ]
    )


def test_gh_pr_comment_rejects_empty_body(mock_run_command: patch) -> None:
    with _auth_context("write"):
        result = gh_project.gh_pr_comment("my-org/repo", 42, "   ")
    assert "comment body cannot be empty" in result
    mock_run_command.assert_not_called()


def test_gh_pr_link_issue_passes_cross_repo(mock_run_command: patch) -> None:
    with (
        _auth_context("write"),
        patch.object(
            gh_project,
            "_link_pull_request_to_issue",
            return_value="ok",
        ) as mock_link,
    ):
        gh_project.gh_pr_link_issue(
            "my-org/app",
            42,
            7,
            issue_repository="my-org/other",
        )
    mock_link.assert_called_once_with(
        repository="my-org/app",
        pr_number=42,
        issue_number=7,
        issue_repository="my-org/other",
    )
    mock_run_command.assert_not_called()


def test_gh_project_item_edit_builds_argv(mock_run_command: patch) -> None:
    with _auth_context("write"):
        gh_project.gh_project_item_edit(
            "my-org",
            item_id="ITEM_ID",
            project_id="PROJ_ID",
            field_id="FIELD_ID",
            single_select_option_id="OPT_ID",
        )
    mock_run_command.assert_called_once_with(
        [
            "gh",
            "project",
            "item-edit",
            "--id",
            "ITEM_ID",
            "--project-id",
            "PROJ_ID",
            "--field-id",
            "FIELD_ID",
            "--single-select-option-id",
            "OPT_ID",
            "--format",
            "json",
        ],
        env_vars={"GITHUB_TARGET_ORG": "my-org"},
    )


def test_gh_project_rejects_disallowed_owner() -> None:
    with (
        patch.object(gh_project, "validate_github_organization", return_value=False),
        _auth_context("read"),
    ):
        result = gh_project.gh_project_list("evil-org")
    assert result.startswith("Error:")
    assert "evil-org" in result


def test_gh_project_command_failure_message(mock_run_command: patch) -> None:
    mock_run_command.return_value = "Error: Command is not allowed"
    with _auth_context("read"):
        result = gh_project.gh_project_view("my-org", 1)
    assert result.startswith("Failed to run gh project view:")


def test_gh_project_write_tool_denies_read_access() -> None:
    with _auth_context("read"), pytest.raises(AgentAuthorizationError):
        gh_project.gh_project_item_add("my-org", 1, "https://github.com/x/y/issues/1")


def test_gh_project_list_allowed_by_command_policy() -> None:
    assert cl.is_command_safe(["gh", "project", "list", "--owner", "org"]) is True  # nosec


def test_gh_project_item_add_allowed_by_command_policy() -> None:
    assert (
        cl.is_command_safe(
            ["gh", "project", "item-add", "1", "--owner", "org", "--url", "http://x"]
        )
        is True
    )  # nosec


def test_gh_project_create_blocked_by_command_policy() -> None:
    assert cl.is_command_safe(["gh", "project", "create", "--owner", "org"]) is False  # nosec


def test_gh_project_delete_blocked_by_command_policy() -> None:
    assert (
        cl.is_command_safe(["gh", "project", "delete", "1", "--owner", "org"]) is False
    )  # nosec


def test_gh_project_field_create_blocked_by_command_policy() -> None:
    assert (
        cl.is_command_safe(["gh", "project", "field-create", "1", "--owner", "org"])
        is False
    )  # nosec


# ---------------------------------------------------------------------------
# PR status placement (spec: "Place new PR items by GitHub PR status")
# ---------------------------------------------------------------------------


def test_gh_pr_status_open_non_draft_pr(mock_run_command: patch) -> None:
    """gh_pr_status returns JSON for an open, non-draft PR (maps to Ready)."""
    pr_json = json.dumps(
        {
            "state": "OPEN",
            "isDraft": False,
            "mergedAt": None,
            "title": "feat: add widget",
            "url": "https://github.com/my-org/repo/pull/42",
        }
    )
    mock_run_command.return_value = pr_json
    url = "https://github.com/my-org/repo/pull/42"
    with _auth_context("read"):
        result = gh_project.gh_pr_status(url)
    data = json.loads(result)
    assert data["state"] == "OPEN"
    assert data["isDraft"] is False
    assert data["mergedAt"] is None


def test_gh_pr_status_merged_pr(mock_run_command: patch) -> None:
    """gh_pr_status returns JSON for a merged PR (maps to Merged)."""
    pr_json = json.dumps(
        {
            "state": "MERGED",
            "isDraft": False,
            "mergedAt": "2024-01-15T10:00:00Z",
            "title": "fix: resolve crash",
            "url": "https://github.com/my-org/repo/pull/99",
        }
    )
    mock_run_command.return_value = pr_json
    url = "https://github.com/my-org/repo/pull/99"
    with _auth_context("read"):
        result = gh_project.gh_pr_status(url)
    data = json.loads(result)
    assert data["state"] == "MERGED"
    assert data["mergedAt"] is not None


def test_gh_pr_status_draft_pr(mock_run_command: patch) -> None:
    """gh_pr_status returns JSON for a draft PR (maps to In progress)."""
    pr_json = json.dumps(
        {
            "state": "OPEN",
            "isDraft": True,
            "mergedAt": None,
            "title": "WIP: new feature",
            "url": "https://github.com/my-org/repo/pull/55",
        }
    )
    mock_run_command.return_value = pr_json
    url = "https://github.com/my-org/repo/pull/55"
    with _auth_context("read"):
        result = gh_project.gh_pr_status(url)
    data = json.loads(result)
    assert data["state"] == "OPEN"
    assert data["isDraft"] is True


def test_gh_pr_status_closed_not_merged_pr(mock_run_command: patch) -> None:
    """gh_pr_status returns JSON for a closed (not merged) PR (maps to To triage)."""
    pr_json = json.dumps(
        {
            "state": "CLOSED",
            "isDraft": False,
            "mergedAt": None,
            "title": "abandoned: old approach",
            "url": "https://github.com/my-org/repo/pull/10",
        }
    )
    mock_run_command.return_value = pr_json
    url = "https://github.com/my-org/repo/pull/10"
    with _auth_context("read"):
        result = gh_project.gh_pr_status(url)
    data = json.loads(result)
    assert data["state"] == "CLOSED"
    assert data["mergedAt"] is None


def test_gh_pr_status_requires_pr_url(mock_run_command: patch) -> None:
    """gh_pr_status rejects empty URL."""
    with _auth_context("read"):
        result = gh_project.gh_pr_status("")
    assert result.startswith("Error:")
    mock_run_command.assert_not_called()


def test_gh_pr_status_allowed_by_command_policy() -> None:
    """gh pr view is allowed by the command policy (needed for PR status placement)."""
    url = "https://github.com/my-org/repo/pull/42"
    assert (
        cl.is_command_safe(
            ["gh", "pr", "view", url, "--json", "state,isDraft,mergedAt,title,url"]
        )
        is True
    )  # nosec
