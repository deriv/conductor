"""Issue-to-Spec must record the spec PR + OpenSpec change and guarantee the backlink.

The Spec Agent is only *asked* to put `Relates to #N` in the spec PR body; Spec-to-PR
later depends on that link to find the originating issue. `_record_spec_links` writes
it deterministically instead of trusting the model.
"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from scripts.issue_to_pr import run_issue_to_spec_agent as runner
from scripts.issue_to_pr.preflight import IssueContext
from scripts.issue_to_pr.spec_classifier import SpecClassification
from scripts.issue_to_pr.verifier_links import VerifierLinks

REPO = "your-org/your-app"
SPEC_PR_URL = f"https://github.com/{REPO}/pull/12"
CHANGE = "openspec/changes/align-home-app-ui-to-live-all-pages"


def _issue() -> IssueContext:
    return IssueContext(
        repository=REPO,
        number=7,
        title="Align home page with live",
        body="The header spacing differs from production.",
        state="open",
        html_url=f"https://github.com/{REPO}/issues/7",
        labels=["create-spec"],
        default_branch="master",
    )


def test_resolves_change_and_patches_the_pr_backlink() -> None:
    with (
        patch.object(runner, "openspec_change_from_pr", return_value=CHANGE),
        patch.object(runner, "ensure_relates_to_trailer") as trailer,
    ):
        links = runner._record_spec_links("t", _issue(), SPEC_PR_URL)

    assert links.spec_pr == SPEC_PR_URL
    assert links.openspec_change == CHANGE
    assert trailer.call_args.args == ("t", REPO, 12, 7)
    assert trailer.call_args.kwargs["links"].openspec_change == CHANGE


def test_still_patches_the_backlink_when_the_change_cannot_be_resolved() -> None:
    """A missing change path must not cost us the issue backlink."""
    with (
        patch.object(runner, "openspec_change_from_pr", return_value=None),
        patch.object(runner, "ensure_relates_to_trailer") as trailer,
    ):
        links = runner._record_spec_links("t", _issue(), SPEC_PR_URL)

    assert links.spec_pr == SPEC_PR_URL
    assert links.openspec_change == ""
    trailer.assert_called_once()


def test_change_lookup_failure_is_swallowed() -> None:
    with (
        patch.object(
            runner, "openspec_change_from_pr", side_effect=RuntimeError("api down")
        ),
        patch.object(runner, "ensure_relates_to_trailer") as trailer,
    ):
        links = runner._record_spec_links("t", _issue(), SPEC_PR_URL)

    assert links.openspec_change == ""
    trailer.assert_called_once()


def test_unparseable_pr_url_records_nothing_extra() -> None:
    with patch.object(runner, "ensure_relates_to_trailer") as trailer:
        links = runner._record_spec_links("t", _issue(), "not-a-pr-url")

    assert links.spec_pr == "not-a-pr-url"
    assert links.openspec_change == ""
    trailer.assert_not_called()


def test_completed_run_prints_and_outputs_pr_url(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    output = tmp_path / "github_output"
    monkeypatch.setenv("GH_TOKEN", "t")
    monkeypatch.setenv("ISSUE_TO_PR_CI_MODE", "true")
    monkeypatch.setenv("REPOSITORY", REPO)
    monkeypatch.setenv("ISSUE_NUMBER", "7")
    monkeypatch.setenv("SKIP_IF_PR_EXISTS", "false")
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))

    classification = SpecClassification(
        should_create_spec=True,
        confidence=1.0,
        reason="user-facing change",
        suggested_change_name="align-home",
    )
    with (
        patch.object(runner, "fetch_issue_context", return_value=_issue()),
        patch.object(
            runner, "classify_issue_for_spec", AsyncMock(return_value=classification)
        ),
        patch.object(
            runner,
            "_run_propose_flow_async",
            AsyncMock(return_value=f"Opened {SPEC_PR_URL}"),
        ),
        patch.object(runner, "_post_issue_comment"),
        patch.object(runner, "post_running_comment"),
        patch.object(
            runner,
            "_record_spec_links",
            return_value=VerifierLinks(spec_pr=SPEC_PR_URL, openspec_change=CHANGE),
        ),
        patch.object(runner, "_ensure_spec_pr_draft") as ensure_draft,
    ):
        runner.main()

    ensure_draft.assert_called_once_with("t", SPEC_PR_URL)
    assert f"PR_URL={SPEC_PR_URL}" in capsys.readouterr().out
    assert f"pr_url={SPEC_PR_URL}" in output.read_text()


def test_silent_agent_response_falls_back_to_the_pr_github_knows_about(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A spec PR that exists must be recorded even when the prose never names it."""
    output = tmp_path / "github_output"
    monkeypatch.setenv("GH_TOKEN", "t")
    monkeypatch.setenv("ISSUE_TO_PR_CI_MODE", "true")
    monkeypatch.setenv("REPOSITORY", REPO)
    monkeypatch.setenv("ISSUE_NUMBER", "7")
    monkeypatch.setenv("SKIP_IF_PR_EXISTS", "false")
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))

    classification = SpecClassification(
        should_create_spec=True,
        confidence=1.0,
        reason="user-facing change",
        suggested_change_name="align-home",
    )
    with (
        patch.object(runner, "fetch_issue_context", return_value=_issue()),
        patch.object(
            runner, "classify_issue_for_spec", AsyncMock(return_value=classification)
        ),
        patch.object(
            runner,
            "_run_propose_flow_async",
            AsyncMock(return_value="Spec proposal is ready for review."),
        ),
        patch.object(runner, "open_pr_url_for_issue", return_value=SPEC_PR_URL),
        patch.object(runner, "_post_issue_comment"),
        patch.object(runner, "post_running_comment"),
        patch.object(
            runner,
            "_record_spec_links",
            return_value=VerifierLinks(spec_pr=SPEC_PR_URL, openspec_change=CHANGE),
        ),
        patch.object(runner, "_ensure_spec_pr_draft"),
        patch.object(runner, "_record_stage") as record_stage,
    ):
        runner.main()

    assert record_stage.call_args.kwargs["status"] == "completed"
    assert record_stage.call_args.kwargs.get("error_summary") is None
    assert record_stage.call_args.kwargs["spec_pr_url"] == SPEC_PR_URL
    assert f"PR_URL={SPEC_PR_URL}" in capsys.readouterr().out
    assert f"pr_url={SPEC_PR_URL}" in output.read_text()


def test_agent_declining_to_open_a_pr_is_skipped_not_failed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The Propose prompt lets the agent stop and comment — that is a decision, not a failure."""
    output = tmp_path / "github_output"
    monkeypatch.setenv("GH_TOKEN", "t")
    monkeypatch.setenv("ISSUE_TO_PR_CI_MODE", "true")
    monkeypatch.setenv("REPOSITORY", REPO)
    monkeypatch.setenv("ISSUE_NUMBER", "7")
    monkeypatch.setenv("SKIP_IF_PR_EXISTS", "false")
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))

    classification = SpecClassification(
        should_create_spec=True,
        confidence=1.0,
        reason="user-facing change",
        suggested_change_name="align-home",
    )
    declined = "Skipped: issue #7 is already specified by REQ-align-home."
    posted: list[str] = []
    with (
        patch.object(runner, "fetch_issue_context", return_value=_issue()),
        patch.object(
            runner, "classify_issue_for_spec", AsyncMock(return_value=classification)
        ),
        patch.object(
            runner, "_run_propose_flow_async", AsyncMock(return_value=declined)
        ),
        patch.object(runner, "open_pr_url_for_issue", return_value=None),
        patch.object(
            runner,
            "_post_issue_comment",
            side_effect=lambda _token, _issue, body: posted.append(body),
        ),
        patch.object(runner, "post_running_comment"),
        patch.object(runner, "_record_stage") as record_stage,
    ):
        runner.main()

    assert record_stage.call_args.kwargs["status"] == "skipped"
    assert "skipped" in posted[-1].lower()
    assert declined in posted[-1], "the agent's reasoning must survive to the issue"
    assert "skipped=true" in output.read_text()


def test_duplicate_run_outputs_and_records_existing_spec_pr(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    output = tmp_path / "github_output"
    monkeypatch.setenv("GH_TOKEN", "t")
    monkeypatch.setenv("ISSUE_TO_PR_CI_MODE", "true")
    monkeypatch.setenv("REPOSITORY", REPO)
    monkeypatch.setenv("ISSUE_NUMBER", "7")
    monkeypatch.setenv("SKIP_IF_PR_EXISTS", "true")
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))

    with (
        patch.object(runner, "fetch_issue_context", return_value=_issue()),
        patch.object(runner, "open_pr_url_for_issue", return_value=SPEC_PR_URL),
        patch.object(runner, "_post_issue_comment"),
        patch.object(runner, "post_running_comment"),
        patch.object(runner, "_record_stage") as record_stage,
    ):
        runner.main()

    text = output.read_text()
    assert f"pr_url={SPEC_PR_URL}" in text
    assert "linked_issue_number=7" in text
    assert f"PR_URL={SPEC_PR_URL}" in capsys.readouterr().out
    assert record_stage.call_args.kwargs["spec_pr_url"] == SPEC_PR_URL
    assert record_stage.call_args.kwargs["artifact_urls"] == [SPEC_PR_URL]


def test_classification_skip_does_not_route_to_issue_to_pr() -> None:
    """A skip comment must not suggest conductor-fix for a small bug."""
    classification = SpecClassification(
        should_create_spec=False,
        confidence=0.9,
        reason="Not actionable: this is a question, not a change request.",
        suggested_change_name="",
    )
    posted: list[str] = []

    def _capture(_token: str, _issue: IssueContext, body: str) -> None:
        posted.append(body)

    with (
        patch.object(runner, "_post_issue_comment", side_effect=_capture),
        patch.object(runner, "_write_github_output"),
    ):
        runner._record_classification_skip(_issue(), classification, "t")

    assert posted, "expected a skip comment"
    comment = posted[0]
    assert "not actionable" in comment.lower()
    assert "conductor-fix" not in comment
    assert "Issue-to-PR" in comment
    assert "A spec is required for any fix or code change" in comment


def test_agent_failure_after_opening_spec_pr_is_completed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The planner can open the spec PR and then die; GitHub is the source of truth."""
    output = tmp_path / "github_output"
    monkeypatch.setenv("GH_TOKEN", "t")
    monkeypatch.setenv("ISSUE_TO_PR_CI_MODE", "true")
    monkeypatch.setenv("REPOSITORY", REPO)
    monkeypatch.setenv("ISSUE_NUMBER", "7")
    monkeypatch.setenv("SKIP_IF_PR_EXISTS", "false")
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))

    classification = SpecClassification(
        should_create_spec=True,
        confidence=1.0,
        reason="user-facing change",
        suggested_change_name="align-home",
    )
    with (
        patch.object(runner, "fetch_issue_context", return_value=_issue()),
        patch.object(
            runner, "classify_issue_for_spec", AsyncMock(return_value=classification)
        ),
        patch.object(
            runner,
            "_run_propose_flow_async",
            AsyncMock(side_effect=RuntimeError("conductor-server is redeploying")),
        ),
        patch.object(runner, "open_pr_url_for_issue", return_value=SPEC_PR_URL),
        patch.object(runner, "_post_issue_comment") as post_comment,
        patch.object(runner, "post_running_comment"),
        patch.object(
            runner,
            "_record_spec_links",
            return_value=VerifierLinks(spec_pr=SPEC_PR_URL, openspec_change=CHANGE),
        ),
        patch.object(runner, "_ensure_spec_pr_draft") as ensure_draft,
        patch.object(runner, "_record_stage") as record_stage,
    ):
        runner.main()

    assert record_stage.call_args.kwargs["status"] == "completed"
    assert record_stage.call_args.kwargs["spec_pr_url"] == SPEC_PR_URL
    ensure_draft.assert_called_once_with("t", SPEC_PR_URL)
    assert "completed" in post_comment.call_args.args[2]
    assert f"PR_URL={SPEC_PR_URL}" in capsys.readouterr().out
    assert f"pr_url={SPEC_PR_URL}" in output.read_text()


def test_agent_failure_without_a_spec_pr_still_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GH_TOKEN", "t")
    monkeypatch.setenv("ISSUE_TO_PR_CI_MODE", "true")
    monkeypatch.setenv("REPOSITORY", REPO)
    monkeypatch.setenv("ISSUE_NUMBER", "7")
    monkeypatch.setenv("SKIP_IF_PR_EXISTS", "false")

    classification = SpecClassification(
        should_create_spec=True,
        confidence=1.0,
        reason="user-facing change",
        suggested_change_name="align-home",
    )
    with (
        patch.object(runner, "fetch_issue_context", return_value=_issue()),
        patch.object(
            runner, "classify_issue_for_spec", AsyncMock(return_value=classification)
        ),
        patch.object(
            runner,
            "_run_propose_flow_async",
            AsyncMock(side_effect=RuntimeError("agent run failed")),
        ),
        patch.object(runner, "open_pr_url_for_issue", return_value=None),
        patch.object(runner, "_post_issue_comment") as post_comment,
        patch.object(runner, "post_running_comment"),
        patch.object(runner, "_record_stage") as record_stage,
        pytest.raises(RuntimeError, match="agent run failed"),
    ):
        runner.main()

    assert record_stage.call_args.kwargs["status"] == "failed"
    assert "failed" in post_comment.call_args.args[2]


def test_spec_pr_stop_when_throttles_github_reads() -> None:
    issue = _issue()
    with (
        patch.object(
            runner, "refresh_installation_token", return_value="fresh"
        ) as refresh,
        patch.object(runner, "open_pr_url_for_issue", return_value=None) as lookup,
        patch.object(runner.time, "monotonic", side_effect=[10.0, 20.0, 80.0]),
    ):
        check = runner._spec_pr_stop_when(issue, "stale")
        assert check() is False
        assert check() is False
        assert check() is False
    assert refresh.call_count == 2
    assert lookup.call_count == 2


def test_spec_pr_stop_when_fires_once_github_shows_the_pr() -> None:
    with (
        patch.object(runner, "refresh_installation_token", return_value="fresh"),
        patch.object(runner, "open_pr_url_for_issue", return_value=SPEC_PR_URL),
        patch.object(runner.time, "monotonic", return_value=10.0),
    ):
        assert runner._spec_pr_stop_when(_issue(), "stale")() is True
