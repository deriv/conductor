"""Spec-to-PR must record the implementation PR on the issue the loop started from.

Without this the issue only ever carries the spec PR, and the `verifier` workflow in
your-org/your-repo — whose sole input is an issue number — has no way to
reach the implementation.
"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts.issue_to_pr import run_issue_to_pr_agent as runner
from scripts.issue_to_pr.spec_context import PullRequestContext, SpecContext
from scripts.issue_to_pr.verifier_links import BLOCK_MARKER, parse_links_block

REPO = "your-org/your-app"
SPEC_PR_URL = f"https://github.com/{REPO}/pull/12"
IMPL_PR_URL = f"https://github.com/{REPO}/pull/34"
CHANGE = "openspec/changes/align-home-app-ui-to-live-all-pages"


def _spec() -> SpecContext:
    return SpecContext(
        repository=REPO,
        feature_path=CHANGE,
        spec_path=f"{CHANGE}/specs/home-page/spec.md",
        spec_content="# Home Page Specification\n",
        artifacts=(),
        spec_diff="",
        file_status="added",
        source_pr=PullRequestContext(
            repository=REPO,
            number=12,
            title="Add home page spec",
            body="Relates to #7",
            state="closed",
            merged=True,
            html_url=SPEC_PR_URL,
            merge_commit_sha="deadbeef",
            base_ref="master",
            head_ref="spec/home-page",
            author="conductor-bot",
        ),
        default_branch="master",
    )


def test_comments_on_the_linked_issue_with_a_parseable_links_block() -> None:
    with (
        patch.object(runner, "resolve_linked_issue", return_value=7),
        patch.object(runner, "_post_comment") as post,
        patch.object(runner, "ensure_relates_to_trailer") as trailer,
    ):
        linked = runner._record_implementation_on_issue(
            token="t", spec=_spec(), pr_url=IMPL_PR_URL
        )

    assert linked == 7
    (_token, repository, number, body) = post.call_args.args
    assert (repository, number) == (REPO, 7)
    assert IMPL_PR_URL in body
    assert BLOCK_MARKER in body

    links = parse_links_block(body)
    assert links.implementation_pr == IMPL_PR_URL
    assert links.spec_pr == SPEC_PR_URL
    assert links.openspec_change == CHANGE
    # Closes must land on the PR that carries the implementation (34), not only
    # the historical source_pr number when they diverge.
    assert trailer.call_args.args[:4] == ("t", REPO, 34, 7)
    assert trailer.call_args.kwargs["links"].implementation_pr == IMPL_PR_URL


def test_no_pr_url_means_nothing_to_record() -> None:
    with patch.object(runner, "_post_comment") as post:
        assert (
            runner._record_implementation_on_issue(token="t", spec=_spec(), pr_url=None)
            is None
        )
    post.assert_not_called()


def test_missing_backlink_is_skipped_not_fatal() -> None:
    """A spec PR predating the trailer has no way home — warn and carry on."""
    with (
        patch.object(runner, "resolve_linked_issue", return_value=None),
        patch.object(runner, "lookup_pipeline_by_spec_pr", return_value=None),
        patch.object(runner, "_post_comment") as post,
        patch.object(runner, "ensure_relates_to_trailer") as trailer,
    ):
        assert (
            runner._record_implementation_on_issue(
                token="t", spec=_spec(), pr_url=IMPL_PR_URL
            )
            is None
        )
    post.assert_not_called()
    trailer.assert_not_called()


def test_dashboard_fallback_still_upgrades_closes() -> None:
    """PR body may lack Relates; dashboard row still knows the source issue."""
    with (
        patch.object(runner, "resolve_linked_issue", return_value=None),
        patch.object(
            runner,
            "lookup_pipeline_by_spec_pr",
            return_value={"source_issue_number": 7},
        ),
        patch.object(runner, "_post_comment"),
        patch.object(runner, "ensure_relates_to_trailer") as trailer,
    ):
        linked = runner._record_implementation_on_issue(
            token="t", spec=_spec(), pr_url=SPEC_PR_URL
        )

    assert linked == 7
    assert trailer.call_args.args[:4] == ("t", REPO, 12, 7)


def test_comment_failure_still_upgrades_closes() -> None:
    """Issue comment is advisory; Closes on the PR must not depend on it."""
    with (
        patch.object(runner, "resolve_linked_issue", return_value=7),
        patch.object(runner, "_post_comment", side_effect=RuntimeError("403")),
        patch.object(runner, "ensure_relates_to_trailer") as trailer,
    ):
        assert (
            runner._record_implementation_on_issue(
                token="t", spec=_spec(), pr_url=SPEC_PR_URL
            )
            == 7
        )
    assert trailer.call_args.args[:4] == ("t", REPO, 12, 7)


def test_lookup_failure_falls_through_to_dashboard() -> None:
    with (
        patch.object(
            runner, "resolve_linked_issue", side_effect=RuntimeError("api down")
        ),
        patch.object(runner, "lookup_pipeline_by_spec_pr", return_value=None),
        patch.object(runner, "_post_comment") as post,
        patch.object(runner, "ensure_relates_to_trailer") as trailer,
    ):
        assert (
            runner._record_implementation_on_issue(
                token="t", spec=_spec(), pr_url=IMPL_PR_URL
            )
            is None
        )
    post.assert_not_called()
    trailer.assert_not_called()
