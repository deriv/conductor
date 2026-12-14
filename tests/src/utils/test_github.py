"""Tests for shared GitHub URL helpers."""

from src.utils import github as github_utils


def test_normalize_repo_slug_from_ssh() -> None:
    assert (
        github_utils.normalize_repo_slug("git@github.com:your-org/conductor.git")
        == "your-org/conductor"
    )  # nosec


def test_normalize_repo_slug_from_https() -> None:
    assert (
        github_utils.normalize_repo_slug("https://github.com/your-org/conductor.git")
        == "your-org/conductor"
    )  # nosec


def test_to_https_repo_url_from_shorthand() -> None:
    assert (
        github_utils.to_https_repo_url("your-org/business-rules")
        == "https://github.com/your-org/business-rules.git"
    )  # nosec


def test_to_https_repo_url_from_ssh() -> None:
    assert (
        github_utils.to_https_repo_url("git@github.com:owner/repo.git")
        == "https://github.com/owner/repo.git"
    )  # nosec


def test_append_pull_request_creator_attribution_adds_footer() -> None:
    result = github_utils.append_pull_request_creator_attribution(
        "## Summary\n- fix",
        "bob@your-domain.com",
    )
    assert result.endswith("**Created by:** bob@your-domain.com")  # nosec


def test_append_pull_request_creator_attribution_skips_when_requested_by_present() -> (
    None
):
    body = "## Summary\n\n*Requested by:* bob@your-domain.com"
    result = github_utils.append_pull_request_creator_attribution(
        body,
        "bob@your-domain.com",
    )
    assert result == body  # nosec
    assert "Created by" not in result  # nosec


def test_append_pull_request_creator_attribution_skips_when_created_by_present() -> (
    None
):
    body = "## Summary\n\n**Created by:** bob@your-domain.com"
    result = github_utils.append_pull_request_creator_attribution(
        body,
        "other@example.com",
    )
    assert result == body  # nosec
