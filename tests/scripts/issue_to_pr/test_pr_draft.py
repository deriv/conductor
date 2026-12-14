"""Spec PRs stay drafts until Spec-to-PR marks them ready."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from scripts.issue_to_pr.pr_draft import (
    parse_pull_request_url,
    set_pull_request_draft,
    set_pull_request_draft_from_url,
)


def test_parse_pull_request_url() -> None:
    assert parse_pull_request_url(
        "Opened https://github.com/your-org/your-app/pull/740"
    ) == ("your-org/your-app", 740)
    assert parse_pull_request_url("not a pr") is None


def _client(*, draft: bool, errors: list[dict[str, str]] | None = None) -> MagicMock:
    current = MagicMock()
    current.json.return_value = {"draft": draft, "node_id": "PR_node"}
    current.raise_for_status.return_value = None
    mutated = MagicMock()
    mutated.status_code = 200
    mutated.raise_for_status.return_value = None
    mutated.json.return_value = {"errors": errors} if errors else {"data": {}}
    client = MagicMock()
    client.get.return_value = current
    client.post.return_value = mutated
    client.__enter__.return_value = client
    client.__exit__.return_value = False
    return client


def test_set_pull_request_draft_converts_when_ready() -> None:
    client = _client(draft=False)

    with patch("scripts.issue_to_pr.pr_draft.httpx.Client", return_value=client):
        set_pull_request_draft("t", "your-org/demo", 12, draft=True)

    assert client.post.call_args.args[0].endswith("/graphql")
    body = client.post.call_args.kwargs["json"]
    assert "convertPullRequestToDraft" in body["query"]
    assert body["variables"] == {"id": "PR_node"}


def test_set_pull_request_draft_marks_ready_when_draft() -> None:
    client = _client(draft=True)

    with patch("scripts.issue_to_pr.pr_draft.httpx.Client", return_value=client):
        set_pull_request_draft("t", "your-org/demo", 12, draft=False)

    assert client.post.call_args.args[0].endswith("/graphql")
    assert (
        "markPullRequestReadyForReview"
        in (client.post.call_args.kwargs["json"]["query"])
    )


def test_set_pull_request_draft_raises_on_graphql_error() -> None:
    client = _client(draft=True, errors=[{"type": "FORBIDDEN", "message": "nope"}])

    with (
        patch("scripts.issue_to_pr.pr_draft.httpx.Client", return_value=client),
        pytest.raises(RuntimeError, match="markPullRequestReadyForReview failed"),
    ):
        set_pull_request_draft("t", "your-org/demo", 12, draft=False)


def test_set_pull_request_draft_tolerates_unprocessable_race() -> None:
    client = _client(draft=True, errors=[{"type": "UNPROCESSABLE", "message": "state"}])

    with patch("scripts.issue_to_pr.pr_draft.httpx.Client", return_value=client):
        set_pull_request_draft("t", "your-org/demo", 12, draft=False)


def test_set_pull_request_draft_skips_when_already_desired() -> None:
    client = _client(draft=True)

    with patch("scripts.issue_to_pr.pr_draft.httpx.Client", return_value=client):
        set_pull_request_draft("t", "your-org/demo", 12, draft=True)

    client.post.assert_not_called()


def test_set_pull_request_draft_from_url() -> None:
    with patch("scripts.issue_to_pr.pr_draft.set_pull_request_draft") as setter:
        assert set_pull_request_draft_from_url(
            "t", "https://github.com/your-org/demo/pull/9", draft=True
        )
    setter.assert_called_once_with("t", "your-org/demo", 9, draft=True)
    assert set_pull_request_draft_from_url("t", "nope", draft=True) is False
