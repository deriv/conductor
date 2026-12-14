"""Unit tests for issue-to-PR shared workflow preflight logic."""

from __future__ import annotations

from unittest.mock import MagicMock

from scripts.issue_to_pr.preflight import (
    IssueContext,
    open_pr_url_for_issue,
    run_preflight,
)


def _issue(*, state: str = "open") -> IssueContext:
    return IssueContext(
        repository="owner/repo",
        number=42,
        title="Fix login timeout",
        body="Users cannot log in after 30s.",
        state=state,
        html_url="https://github.com/owner/repo/issues/42",
        labels=["conductor-fix"],
        default_branch="master",
    )


def test_run_preflight_skips_closed_issue() -> None:
    result = run_preflight(
        _issue(state="closed"),
        skip_if_pr_exists=True,
        token="token",
    )
    assert result.skip is True
    assert "closed" in result.reason.lower()


def test_run_preflight_proceeds_for_open_issue_without_pr(monkeypatch) -> None:
    monkeypatch.setattr(
        "scripts.issue_to_pr.preflight.open_pr_url_for_issue",
        lambda *_args, **_kwargs: None,
    )
    result = run_preflight(
        _issue(),
        skip_if_pr_exists=True,
        token="token",
    )
    assert result.skip is False


def test_open_pr_url_for_issue_detects_fixes_reference() -> None:
    mock_client = MagicMock()
    pulls_response = MagicMock()
    pulls_response.raise_for_status.return_value = None
    pulls_response.json.return_value = [
        {
            "title": "Fix login",
            "body": "This fixes #42 for the timeout bug.",
            "html_url": "https://github.com/owner/repo/pull/77",
        }
    ]
    timeline_response = MagicMock()
    timeline_response.status_code = 200
    timeline_response.json.return_value = []

    def fake_get(url: str, **kwargs: object) -> MagicMock:
        if url.endswith("/pulls"):
            return pulls_response
        if url.endswith("/timeline"):
            return timeline_response
        raise AssertionError(f"Unexpected URL: {url}")

    mock_client.get.side_effect = fake_get

    assert (
        open_pr_url_for_issue(
            "token",
            "owner/repo",
            42,
            client=mock_client,
        )
        == "https://github.com/owner/repo/pull/77"
    )


def test_run_preflight_skips_when_open_pr_exists(monkeypatch) -> None:
    monkeypatch.setattr(
        "scripts.issue_to_pr.preflight.open_pr_url_for_issue",
        lambda *_args, **_kwargs: "https://github.com/owner/repo/pull/77",
    )
    result = run_preflight(_issue(), skip_if_pr_exists=True, token="token")
    assert result.skip is True
    assert "open pull request" in result.reason.lower()
    assert "https://github.com/owner/repo/pull/77" in result.reason
    assert result.existing_pr_url == "https://github.com/owner/repo/pull/77"


def test_run_preflight_ignores_existing_pr_when_disabled(monkeypatch) -> None:
    monkeypatch.setattr(
        "scripts.issue_to_pr.preflight.open_pr_url_for_issue",
        lambda *_args, **_kwargs: "https://github.com/owner/repo/pull/77",
    )
    result = run_preflight(_issue(), skip_if_pr_exists=False, token="token")
    assert result.skip is False


def test_open_pr_url_for_issue_paginates_pulls() -> None:
    mock_client = MagicMock()
    page_one = MagicMock()
    page_one.raise_for_status.return_value = None
    page_one.json.return_value = [{"title": "Unrelated", "body": "No match"}] * 100
    page_two = MagicMock()
    page_two.raise_for_status.return_value = None
    page_two.json.return_value = [
        {
            "title": "Fix",
            "body": "Closes #99",
            "html_url": "https://github.com/owner/repo/pull/101",
        },
    ]
    page_three = MagicMock()
    page_three.raise_for_status.return_value = None
    page_three.json.return_value = []
    timeline_response = MagicMock()
    timeline_response.status_code = 200
    timeline_response.json.return_value = []

    pages: dict[int, MagicMock] = {1: page_one, 2: page_two, 3: page_three}

    def fake_get(url: str, **kwargs: object) -> MagicMock:
        if url.endswith("/pulls"):
            page = kwargs.get("params", {}).get("page", 1)
            return pages.get(page, page_three)
        if url.endswith("/timeline"):
            return timeline_response
        raise AssertionError(f"Unexpected URL: {url}")

    mock_client.get.side_effect = fake_get

    assert (
        open_pr_url_for_issue(
            "token",
            "owner/repo",
            42,
            client=mock_client,
        )
        is None
    )
    assert (
        open_pr_url_for_issue(
            "token",
            "owner/repo",
            99,
            client=mock_client,
        )
        == "https://github.com/owner/repo/pull/101"
    )
