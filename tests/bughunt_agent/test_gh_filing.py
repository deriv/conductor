"""Tests for code-owned GitHub-first bughunt filing."""

from __future__ import annotations

import json

import pytest

from bughunt_agent.schemas.issue import Issue


def _issue(
    *,
    title: str = "Login button unresponsive on mobile",
    message_ts: str = "1784772798.336599",
    suggested_assignee: str | None = "Sample User",
) -> Issue:
    return Issue.model_validate(
        {
            "bug_name": title,
            "bug_domain": "mobile",
            "product": "Native Mobile App",
            "category": "functional",
            "description": "Clicking login does nothing. Contact qa@example.com.",
            "suggested_assignee": suggested_assignee,
            "suggestion_reasoning": "Owns login" if suggested_assignee else None,
            "status": "to_do",
            "confidence": "high",
            "priority": "P2",
            "labels": "bughunt_mobile",
            "source": {
                "timestamp": "2026-07-23T06:00:00Z",
                "sender": "@Reporter (<@U123>, reporter@example.com)",
                "permalink": "https://example.slack.com/archives/C1/p1784772798336599",
                "channel_id": "C1",
                "message_ts": message_ts,
            },
        }
    )


def test_body_template_redacts_pii_and_optional_sections() -> None:
    from bughunt_agent.tools.gh_filing import build_issue_body

    body = build_issue_body(_issue(), "bughunt_mobile", (42, "Login failure"))

    assert "https://example.slack.com/archives/C1/" in body
    assert "**Message TS:** `1784772798.336599`" in body
    assert "**Product:** Native Mobile App" in body
    assert "**Assigned to:** Sample User" in body
    assert "Possibly related to #42: Login failure" in body
    assert "reporter@example.com" not in body
    assert "qa@example.com" not in body

    minimal = build_issue_body(
        _issue(suggested_assignee=None), "bughunt_mobile", related_issue=None
    )
    assert "Assigned to" not in minimal
    assert "## Related" not in minimal


def test_labels_are_computed_and_sanitized() -> None:
    from bughunt_agent.tools.gh_filing import labels_from_issue

    labels = labels_from_issue(_issue(), "Bughunt Mobile qa@example.com")

    assert labels == [
        "bug",
        "bughunt-mobile-redacted-email",
        "priority:P2",
        "domain:mobile",
        "product:native-mobile-app",
        "category:functional",
        "status:to_do",
        "slack-ts:1784772798.336599",
    ]
    assert all("@" not in label for label in labels)


def test_load_existing_issues_indexes_all_state_sources_and_open_titles(
    monkeypatch,
) -> None:
    from bughunt_agent.tools import gh_filing

    calls: list[str] = []

    def fake_load(owner: str, repo: str, *, state: str, limit: int):
        assert (owner, repo) == ("org", "repo")
        calls.append(state)
        if state == "all":
            return [
                {
                    "number": 7,
                    "state": "closed",
                    "body": "**Message TS:** `1784772798.336599`",
                },
                {
                    "number": 8,
                    "state": "open",
                    "body": "body marker edited away",
                    "labels": [{"name": "bug"}, {"name": "slack-ts:999.1"}],
                },
            ]
        return [{"number": 9, "title": "Login button unresponsive on web"}]

    monkeypatch.setattr(gh_filing, "_load_issue_rows", fake_load)

    index = gh_filing.load_existing_issues("org/repo")

    assert calls == ["all", "open"]
    assert index.message_ts_to_issue == {"1784772798.336599": 7, "999.1": 8}
    assert index.open_titles[0].number == 9


def test_pass_one_skips_open_closed_and_intra_run_duplicates() -> None:
    from bughunt_agent.tools.gh_filing import (
        ExistingIssueIndex,
        check_duplicate,
    )

    index = ExistingIssueIndex(message_ts_to_issue={"1784772798.336599": 7})
    assert check_duplicate(_issue(), index).existing_issue_number == 7

    index.message_ts_to_issue["2.0"] = 99
    assert check_duplicate(_issue(message_ts="2.0"), index).should_skip
    assert not check_duplicate(_issue(message_ts="3.0"), index).should_skip


@pytest.mark.parametrize(
    ("existing_title", "expected_related"),
    [
        ("Login button unresponsive on web", True),
        ("Order total rounds incorrectly", False),
    ],
)
def test_pass_two_flags_only_titles_at_or_above_threshold(
    existing_title: str, expected_related: bool
) -> None:
    from bughunt_agent.tools.gh_filing import (
        ExistingIssueIndex,
        TitleIndexEntry,
        check_duplicate,
        title_tokens,
    )

    index = ExistingIssueIndex(
        open_titles=[TitleIndexEntry(12, existing_title, title_tokens(existing_title))]
    )
    result = check_duplicate(_issue(message_ts="new.1"), index)

    assert (result.related_issue is not None) is expected_related
    assert result.should_skip is False


@pytest.mark.parametrize(
    ("existing_title", "expected_skip"),
    [
        # Identical title: overlap 1.0 >= skip threshold -> not filed.
        ("Login button unresponsive on mobile", True),
        # One token apart: overlap 0.75, between related and skip -> still filed.
        ("Login button unresponsive on web", False),
    ],
)
def test_pass_two_skips_titles_at_or_above_skip_threshold(
    existing_title: str, expected_skip: bool
) -> None:
    from bughunt_agent.tools.gh_filing import (
        ExistingIssueIndex,
        TitleIndexEntry,
        check_duplicate,
        title_tokens,
    )

    index = ExistingIssueIndex(
        open_titles=[TitleIndexEntry(12, existing_title, title_tokens(existing_title))]
    )
    result = check_duplicate(_issue(message_ts="new.1"), index)

    assert result.should_skip is expected_skip
    assert (result.title_duplicate is not None) is expected_skip
    if expected_skip:
        assert result.title_duplicate == (12, existing_title)
        assert result.related_issue is None
    else:
        assert result.related_issue == (12, existing_title)


def test_pass_two_thresholds_are_configurable() -> None:
    from bughunt_agent.tools.gh_filing import (
        ExistingIssueIndex,
        TitleIndexEntry,
        check_duplicate,
        title_tokens,
    )

    title = "Login button unresponsive on web"
    index = ExistingIssueIndex(
        open_titles=[TitleIndexEntry(12, title, title_tokens(title))]
    )

    result = check_duplicate(_issue(message_ts="new.1"), index, skip_threshold=0.75)

    assert result.should_skip is True
    assert result.title_duplicate == (12, title)


def test_file_bug_to_github_returns_identity_and_handles_api_error(monkeypatch) -> None:
    from bughunt_agent.tools import gh_filing

    captured: dict = {}

    def create_success(**kwargs):
        captured.update(kwargs)
        return json.dumps(
            {
                "issue_number": 42,
                "html_url": "https://github.com/org/repo/issues/42",
                "repository": "org/repo",
            }
        )

    monkeypatch.setattr(gh_filing, "_create_github_issue", create_success)
    result = gh_filing.file_bug_to_github(_issue(), "bughunt_mobile", "org/repo")

    assert result["filed"] is True
    assert result["issue_number"] == 42
    assert captured["labels"] == [
        "bug",
        "bughunt_mobile",
        "priority:P2",
        "domain:mobile",
        "product:native-mobile-app",
        "category:functional",
        "status:to_do",
        "slack-ts:1784772798.336599",
    ]
    assert "https://example.slack.com/archives/C1/p1784772798336599" in captured["body"]
    assert "**Message TS:** `1784772798.336599`" in captured["body"]
    assert "reporter@example.com" not in captured["body"]

    monkeypatch.setattr(
        gh_filing, "_create_github_issue", lambda **kwargs: "Failed to create issue"
    )
    assert (
        gh_filing.file_bug_to_github(_issue(), "bughunt_mobile", "org/repo")["filed"]
        is False
    )
