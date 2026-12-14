"""Tests for shared GitHub review tools."""

import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import call, patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from src.tools import github_review as target_module
from src.utils.session_workspace import (
    bind_session_workspace,
    current_session_workspace,
    release_session_workspace,
)


def _fake_executor_file_op(endpoint: str, payload: dict) -> dict:
    """Stand-in for the code-executor HTTP client used in unit tests."""
    if endpoint == "mkdir":
        return {"success": True, "path": payload["path"]}
    if endpoint == "list":
        return {"items": []}
    if endpoint == "rmtree":
        return {"success": True, "path": payload["path"]}
    return {"error": f"unexpected endpoint: {endpoint}"}


def test_code_reviewer_validator_accepts_scp_style_ssh_url(monkeypatch) -> None:
    """SCP-style GitHub URLs should normalize to owner/repo before validation."""
    monkeypatch.setattr(target_module.settings, "ALLOWED_GITHUB_ORGS", "your-org")
    validate = target_module.create_code_reviewer_access_validator()

    result = validate("git@github.com:your-org/conductor.git")

    assert result is None  # nosec


def test_code_reviewer_validator_accepts_second_org(monkeypatch) -> None:
    """Repositories in a second allowed org should be reviewable."""
    monkeypatch.setattr(
        target_module.settings,
        "ALLOWED_GITHUB_ORGS",
        "your-org,conductor-bot,second-org",
    )
    validate = target_module.create_code_reviewer_access_validator()

    result = validate("second-org/specs")

    assert result is None  # nosec


def test_code_reviewer_validator_accepts_primary_org(monkeypatch) -> None:
    """your-org repositories should be reviewable by the Code Reviewer."""
    monkeypatch.setattr(
        target_module.settings,
        "ALLOWED_GITHUB_ORGS",
        "your-org,second-org,third-org,your-ai-org",
    )
    validate = target_module.create_code_reviewer_access_validator()

    result = validate("your-org/conductor")

    assert result is None  # nosec


def test_clone_repository_requires_bound_session() -> None:
    """Cloning must fail clearly when no session workspace is bound."""
    github_tools = target_module.create_review_github_tools(lambda _: None)

    result = github_tools.clone_repository("git@github.com:your-org/conductor.git")

    assert result.startswith("Failed to clone repository: No session workspace")  # nosec


def test_clone_repository_uses_https_git_clone_for_executor_app_auth(
    monkeypatch,
) -> None:
    """Review clones should expose a GitHub HTTPS URL to executor org resolution."""
    monkeypatch.setattr(
        target_module.settings, "CODE_EXECUTOR_URL", "http://code-executor:8001"
    )
    bind_session_workspace("test-session")
    try:
        ws_root = current_session_workspace()
        expected_temp_dir = os.path.join(ws_root, "pr_review_abcdef12")
        expected_repo_path = os.path.join(expected_temp_dir, "conductor")
        github_tools = target_module.create_review_github_tools(lambda _: None)

        with (
            patch.object(
                target_module,
                "call_executor_file_op",
                side_effect=_fake_executor_file_op,
            ),
            patch.object(
                target_module.uuid,
                "uuid4",
                return_value=SimpleNamespace(hex="abcdef1234567890"),
            ),
            patch.object(
                target_module,
                "run_command",
                return_value="clone ok",
            ) as mock_run_command,
        ):
            result = github_tools.clone_repository(
                "git@github.com:your-org/conductor.git",
                branch="qa",
                depth=5,
            )

        assert result == expected_repo_path  # nosec
        mock_run_command.assert_called_once_with(  # nosec
            [
                "git",
                "clone",
                "--depth",
                "5",
                "--branch",
                "qa",
                "--single-branch",
                "https://github.com/your-org/conductor.git",
                expected_repo_path,
            ],
            working_directory=expected_temp_dir,
        )
    finally:
        release_session_workspace()


def test_checkout_pull_request_fetches_pr_head_into_local_branch(monkeypatch) -> None:
    """PR checkout should avoid gh tracking setup and checkout a fetched branch."""
    monkeypatch.setattr(
        target_module.settings, "CODE_EXECUTOR_URL", "http://code-executor:8001"
    )
    bind_session_workspace("test-session")
    try:
        ws_root = current_session_workspace()
        expected_temp_dir = os.path.join(ws_root, "pr_687_abcdef12")
        expected_repo_path = os.path.join(expected_temp_dir, "conductor")
        github_tools = target_module.create_review_github_tools(lambda _: None)

        with (
            patch.object(
                target_module,
                "call_executor_file_op",
                side_effect=_fake_executor_file_op,
            ),
            patch.object(
                target_module.uuid,
                "uuid4",
                return_value=SimpleNamespace(hex="abcdef1234567890"),
            ),
            patch.object(
                target_module,
                "run_command",
                side_effect=["clone ok", "fetch ok", "checkout ok"],
            ) as mock_run_command,
        ):
            result = github_tools.checkout_pull_request("your-org/conductor", 687)

        assert result == expected_repo_path  # nosec
        assert mock_run_command.call_args_list == [  # nosec
            call(
                [
                    "git",
                    "clone",
                    "--depth",
                    "1",
                    "https://github.com/your-org/conductor.git",
                    expected_repo_path,
                ],
                working_directory=expected_temp_dir,
            ),
            call(
                [
                    "git",
                    "fetch",
                    "--depth",
                    "1",
                    "https://github.com/your-org/conductor.git",
                    "pull/687/head:pr-687",
                ],
                working_directory=expected_repo_path,
            ),
            call(["git", "checkout", "pr-687"], working_directory=expected_repo_path),
        ]
    finally:
        release_session_workspace()


def test_review_pull_request_normalizes_action_case() -> None:
    """Uppercase/mixed-case review actions from LLM tool calls should still work."""
    github_tools = target_module.create_review_github_tools(lambda _: None)

    with (
        patch.object(target_module.settings, "REVIEWER_ALLOW_APPROVE", True),
        patch.object(target_module, "_self_authored_pr", return_value=False),
        patch.object(
            target_module, "run_command", return_value="review ok"
        ) as mock_run_command,
    ):
        result = github_tools.review_pull_request(
            "your-org/conductor", 687, "Looks good", "APPROVE"
        )

    assert result == "Review submitted successfully to PR #687 with action: approve"  # nosec
    assert "--approve" in mock_run_command.call_args_list[0].args[0]  # nosec


def test_review_pull_request_demotes_self_approve_to_comment() -> None:
    """The App cannot APPROVE a PR it authored — post a comment instead."""
    github_tools = target_module.create_review_github_tools(lambda _: None)

    with (
        patch.object(target_module.settings, "REVIEWER_ALLOW_APPROVE", True),
        patch.object(target_module, "_self_authored_pr", return_value=True),
        patch.object(
            target_module, "run_command", return_value="review ok"
        ) as mock_run_command,
    ):
        result = github_tools.review_pull_request(
            "your-org/conductor", 687, "Looks good", "approve"
        )

    assert result == "Review submitted successfully to PR #687 with action: comment"  # nosec
    assert "--comment" in mock_run_command.call_args_list[0].args[0]  # nosec
    assert "--approve" not in mock_run_command.call_args_list[0].args[0]  # nosec


def test_review_pull_request_demotes_approve_when_disabled() -> None:
    """REVIEWER_ALLOW_APPROVE=false (default): an APPROVE request posts a COMMENT."""
    github_tools = target_module.create_review_github_tools(lambda _: None)

    with (
        patch.object(target_module.settings, "REVIEWER_ALLOW_APPROVE", False),
        patch.object(target_module, "_self_authored_pr", return_value=False),
        patch.object(
            target_module, "run_command", return_value="review ok"
        ) as mock_run_command,
    ):
        result = github_tools.review_pull_request(
            "your-org/conductor", 687, "Looks good", "Approve"
        )

    assert result.startswith(  # nosec
        "Review submitted successfully to PR #687 with action: comment"
    )
    assert "approve is disabled" in result  # nosec
    assert mock_run_command.call_count == 1  # nosec
    argv = mock_run_command.call_args_list[0].args[0]
    assert "--comment" in argv  # nosec
    assert "--approve" not in argv  # nosec


def test_reviewer_allow_approve_defaults_to_false() -> None:
    from src.config.settings import Settings

    assert Settings.model_fields["REVIEWER_ALLOW_APPROVE"].default is False  # nosec


def test_review_pull_request_request_changes_unaffected_by_approve_setting() -> None:
    github_tools = target_module.create_review_github_tools(lambda _: None)

    with (
        patch.object(target_module.settings, "REVIEWER_ALLOW_APPROVE", False),
        patch.object(target_module, "_self_authored_pr", return_value=False),
        patch.object(
            target_module, "run_command", return_value="review ok"
        ) as mock_run_command,
    ):
        result = github_tools.review_pull_request(
            "your-org/conductor", 687, "Needs work", "request-changes"
        )

    assert result == (  # nosec
        "Review submitted successfully to PR #687 with action: request-changes"
    )
    assert "--request-changes" in mock_run_command.call_args_list[0].args[0]  # nosec


def test_review_pull_request_demotes_self_request_changes_to_comment() -> None:
    """The App cannot REQUEST_CHANGES on a PR it authored — post a comment instead."""
    github_tools = target_module.create_review_github_tools(lambda _: None)

    with (
        patch.object(target_module, "_self_authored_pr", return_value=True),
        patch.object(
            target_module, "run_command", return_value="review ok"
        ) as mock_run_command,
    ):
        result = github_tools.review_pull_request(
            "your-org/conductor",
            687,
            "Needs work",
            "request-changes",
        )

    assert result == "Review submitted successfully to PR #687 with action: comment"  # nosec
    argv = mock_run_command.call_args_list[0].args[0]
    assert "--comment" in argv  # nosec
    assert "--request-changes" not in argv  # nosec


def test_review_pull_request_retries_self_approve_422_as_comment() -> None:
    """If identity lookup misses, GitHub's 422 still becomes a COMMENT."""
    github_tools = target_module.create_review_github_tools(lambda _: None)
    rejection = (
        'Command failed with exit code 1: {"errors":["Review Can not '
        'approve your own pull request"]}'
    )

    with (
        patch.object(target_module.settings, "REVIEWER_ALLOW_APPROVE", True),
        patch.object(target_module, "_self_authored_pr", return_value=False),
        patch.object(
            target_module, "run_command", side_effect=[rejection, "review ok"]
        ) as mock_run_command,
    ):
        result = github_tools.review_pull_request(
            "your-org/conductor", 687, "Looks good", "approve"
        )

    assert result == "Review submitted successfully to PR #687 with action: comment"  # nosec
    assert "--approve" in mock_run_command.call_args_list[0].args[0]  # nosec
    assert "--comment" in mock_run_command.call_args_list[1].args[0]  # nosec


def test_review_pull_request_retries_self_request_changes_422_as_comment() -> None:
    """If identity lookup misses, GitHub's 422 still becomes a COMMENT."""
    github_tools = target_module.create_review_github_tools(lambda _: None)
    rejection = (
        "Command failed with exit code 1: "
        '{"errors":["Review Can not request changes on your own pull request"]}'
    )

    with (
        patch.object(target_module, "_self_authored_pr", return_value=False),
        patch.object(
            target_module, "run_command", side_effect=[rejection, "review ok"]
        ) as mock_run_command,
    ):
        result = github_tools.review_pull_request(
            "your-org/conductor",
            687,
            "Needs work",
            "request-changes",
        )

    assert result == "Review submitted successfully to PR #687 with action: comment"  # nosec
    assert "--request-changes" in mock_run_command.call_args_list[0].args[0]  # nosec
    assert "--comment" in mock_run_command.call_args_list[1].args[0]  # nosec


def test_self_authored_pr_compares_bot_logins(monkeypatch) -> None:
    monkeypatch.setattr(
        target_module.github_app_auth,
        "installation_token",
        lambda _owner: "tok",
    )
    author = httpx.Response(
        200,
        json={"user": {"login": "Conductor[bot]"}},
        request=httpx.Request("GET", "https://api.github.com/repos/o/r/pulls/1"),
    )
    viewer = httpx.Response(
        200,
        json={"data": {"viewer": {"login": "conductor[bot]"}}},
        request=httpx.Request("POST", "https://api.github.com/graphql"),
    )
    with (
        patch.object(target_module.httpx, "get", return_value=author),
        patch.object(target_module.httpx, "post", return_value=viewer),
    ):
        assert target_module._self_authored_pr("your-org/your-app", 742) is True  # nosec

    viewer_other = httpx.Response(
        200,
        json={"data": {"viewer": {"login": "someone-else[bot]"}}},
        request=httpx.Request("POST", "https://api.github.com/graphql"),
    )
    with (
        patch.object(target_module.httpx, "get", return_value=author),
        patch.object(target_module.httpx, "post", return_value=viewer_other),
    ):
        assert target_module._self_authored_pr("your-org/your-app", 742) is False  # nosec


def test_review_pull_request_rejects_invalid_action() -> None:
    """Unknown review actions should still be rejected after normalization."""
    github_tools = target_module.create_review_github_tools(lambda _: None)

    result = github_tools.review_pull_request(
        "your-org/conductor", 687, "Looks good", "reject"
    )

    assert result.startswith("Failed to submit review: Invalid review action 'reject'")  # nosec


def test_checkout_pull_request_returns_fetch_failure(monkeypatch) -> None:
    """Fetch failures should be reported before attempting checkout."""
    monkeypatch.setattr(
        target_module.settings, "CODE_EXECUTOR_URL", "http://code-executor:8001"
    )
    bind_session_workspace("test-session")
    try:
        github_tools = target_module.create_review_github_tools(lambda _: None)

        with (
            patch.object(
                target_module,
                "call_executor_file_op",
                side_effect=_fake_executor_file_op,
            ),
            patch.object(
                target_module,
                "run_command",
                side_effect=["clone ok", "Command failed with exit code 128"],
            ) as mock_run_command,
        ):
            result = github_tools.checkout_pull_request("your-org/conductor", 687)

        assert result.startswith("Failed to fetch PR: Command failed")  # nosec
        assert len(mock_run_command.call_args_list) == 2  # nosec
    finally:
        release_session_workspace()
