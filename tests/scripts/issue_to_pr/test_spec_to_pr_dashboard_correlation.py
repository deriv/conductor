"""Auto-triggered spec-to-pr must join the Slack spec-agent dashboard row."""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from scripts.issue_to_pr import run_issue_to_pr_agent as runner
from scripts.issue_to_pr.spec_context import PullRequestContext, SpecContext

REPO = "your-org/demo"
PIPELINE_ID = "11111111-1111-4111-8111-111111111111"
SPEC_PR = f"https://github.com/{REPO}/pull/12"


def _spec(*, body: str = "Relates to #7") -> SpecContext:
    return SpecContext(
        repository=REPO,
        feature_path="openspec/changes/align-home",
        spec_path="openspec/changes/align-home/proposal.md",
        spec_content="# spec",
        artifacts=(),
        spec_diff="",
        file_status="added",
        source_pr=PullRequestContext(
            repository=REPO,
            number=12,
            title="Spec: align home",
            body=body,
            state="open",
            merged=False,
            html_url=SPEC_PR,
            merge_commit_sha="abc123",
            base_ref="master",
            head_ref="spec/align-home",
            author="conductor-bot",
        ),
    )


def test_resolve_pipeline_run_id_looks_up_slack_row(monkeypatch) -> None:
    monkeypatch.delenv("PIPELINE_RUN_ID", raising=False)
    monkeypatch.setattr(
        runner,
        "lookup_pipeline_run_id",
        lambda *_a, **_k: PIPELINE_ID,
    )
    assert (
        runner._resolve_pipeline_run_id("tok", _spec(), issue_number=7) == PIPELINE_ID
    )


def test_resolve_pipeline_run_id_mints_when_issue_is_known_but_row_missing(
    monkeypatch,
) -> None:
    monkeypatch.delenv("PIPELINE_RUN_ID", raising=False)
    monkeypatch.setattr(runner, "lookup_pipeline_run_id", lambda *_a, **_k: None)
    monkeypatch.setattr(runner, "new_pipeline_run_id", lambda: PIPELINE_ID)
    assert runner._resolve_pipeline_run_id("tok", _spec(body=""), issue_number=7) == (
        PIPELINE_ID
    )


def test_resolve_pipeline_run_id_finds_row_by_feature_pr(monkeypatch) -> None:
    monkeypatch.delenv("PIPELINE_RUN_ID", raising=False)
    monkeypatch.setattr(
        runner,
        "lookup_pipeline_by_spec_pr",
        lambda *_a, **_k: {
            "pipeline_run_id": PIPELINE_ID,
            "source_issue_number": 7,
        },
    )
    assert runner._resolve_pipeline_run_id("tok", _spec(body=""), issue_number=0) == (
        PIPELINE_ID
    )


def test_resolve_linked_issue_falls_back_to_dashboard_spec_pr(monkeypatch) -> None:
    monkeypatch.setattr(runner, "resolve_linked_issue", lambda *_a, **_k: None)
    monkeypatch.setattr(
        runner,
        "lookup_pipeline_by_spec_pr",
        lambda *_a, **_k: {
            "pipeline_run_id": PIPELINE_ID,
            "source_issue_number": 7,
        },
    )
    assert runner._resolve_linked_issue_number("tok", _spec(body="")) == 7


def test_auto_spec_to_pr_records_without_env_pipeline_id(monkeypatch) -> None:
    recorded: list[dict] = []

    def _capture(**kwargs):
        recorded.append(kwargs)
        return True

    monkeypatch.delenv("PIPELINE_RUN_ID", raising=False)
    with (
        patch.object(runner, "build_spec_automation_prompt", return_value="prompt"),
        patch.object(runner, "_resolve_linked_issue_number", return_value=7),
        patch.object(runner, "lookup_pipeline_run_id", return_value=PIPELINE_ID),
        patch.object(runner, "post_running_comment"),
        patch.object(
            runner,
            "_run_agent_async",
            AsyncMock(side_effect=RuntimeError("boom")),
        ),
        patch.object(runner, "_refresh_token", return_value="tok"),
        patch.object(runner, "_post_pull_request_comment"),
        patch.object(runner, "record_from_env", side_effect=_capture),
    ):
        try:
            runner._run_spec_mode(spec=_spec(body=""), token="tok", actor="actions")
        except RuntimeError:
            pass

    assert recorded
    assert recorded[0]["stage"] == "spec_to_pr"
    assert recorded[0]["pipeline_run_id"] == PIPELINE_ID
    assert recorded[0]["source_issue_number"] == 7


def test_already_archived_spec_records_completed_implementation(
    monkeypatch, tmp_path, capsys
) -> None:
    """Re-dispatch after archive must close the dashboard row and emit pr_url."""
    output = tmp_path / "github_output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    spec = _spec()
    recorded: list[dict] = []

    monkeypatch.setattr(runner, "_resolve_linked_issue_number", lambda *_a, **_k: 7)
    monkeypatch.setattr(
        runner, "_resolve_pipeline_run_id", lambda *_a, **_k: PIPELINE_ID
    )
    monkeypatch.setattr(runner, "_record_implementation_on_issue", lambda **_k: 7)
    monkeypatch.setattr(runner, "_post_pull_request_comment", lambda *_a: None)
    monkeypatch.setattr(runner, "_ensure_feature_pr_ready", lambda *_a: None)
    monkeypatch.setattr(runner, "_complete_check_run_from_env", lambda **_k: None)
    monkeypatch.setattr(
        runner, "record_from_env", lambda **kwargs: recorded.append(kwargs) or True
    )
    dispatched: list[tuple] = []
    monkeypatch.setattr(
        "src.ci_browser_jobs.complete._dispatch_spec_to_pr_review",
        lambda dash, *, cycle_start: dispatched.append((dash, cycle_start)),
    )

    runner._record_already_archived_spec(
        spec,
        "OpenSpec change `align-home` is already archived on the source PR, "
        "so the implementation already landed and there is nothing left to apply.",
        "tok",
        actor="actions",
    )

    text = output.read_text()
    assert "status=completed" in text
    assert "skipped=false" in text
    assert f"pr_url={SPEC_PR}" in text
    assert "linked_issue_number=7" in text
    assert f"pipeline_run_id={PIPELINE_ID}" in text
    assert f"PR_URL={SPEC_PR}" in capsys.readouterr().out
    assert recorded[0]["stage"] == "spec_to_pr"
    assert recorded[0]["status"] == "completed"
    assert recorded[0]["implementation_pr_url"] == SPEC_PR
    assert recorded[0]["spec_pr_url"] == SPEC_PR
    assert recorded[0]["source_issue_number"] == 7
    assert recorded[0]["pipeline_run_id"] == PIPELINE_ID
    assert dispatched
    assert dispatched[0][1] == 1
    assert dispatched[0][0]["pr_number"] == spec.source_pr.number
