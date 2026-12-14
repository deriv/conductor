"""Queued verify posts the PR COMMENT after the hub submit has already exited."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

from src.ci_browser_jobs.complete import finalize_job

_MISMATCH = "SPEC-MATCH: MISMATCH\nFEATURE-IMPLEMENTED: NO\nbutton is broken"
_PASS = "SPEC-MATCH: COMPLETE\nFEATURE-IMPLEMENTED: YES\nlooks good"


def _verifier_job() -> dict:
    return {
        "id": "job-1",
        "dashboard": {
            "kind": "verifier",
            "stage": "verifier",
            "mode": "verify",
            "repository": "your-org/demo",
            "source_issue_number": 7,
            "implementation_pr_url": "https://github.com/your-org/demo/pull/34",
            "openspec_change": "openspec/changes/login",
            "pipeline_run_id": "pipe-1",
            "created_by": "bot",
            "dispatch_inputs": {"repository": "your-org/demo", "mode": "verify"},
        },
    }


def test_finalize_verifier_mismatch_posts_comment_and_dispatches_fix() -> None:
    with (
        patch("src.ci_browser_jobs.complete.sync_builder"),
        patch("src.ci_browser_jobs.complete._complete_check_run"),
        patch(
            "scripts.workflow_runs.recorder.record_quality_check_outcome",
            return_value=True,
        ) as qc,
        patch("scripts.workflow_runs.recorder.record_from_env", return_value=True),
        patch(
            "scripts.discovery.run_discovery_agent._extract_filed_issue_urls",
            return_value=[],
        ),
        patch("src.ci_browser_jobs.complete.github_app_auth") as auth,
        patch("src.ci_browser_jobs.complete.httpx.post") as post,
        patch("src.ci_browser_jobs.complete._dispatch_hub") as dispatch,
    ):
        auth.resolve_token.return_value = "tok"
        post.return_value = MagicMock(status_code=200)
        finalize_job(_verifier_job(), agent_status="completed", result_text=_MISMATCH)

    post.assert_called_once()
    assert "/pulls/34/reviews" in post.call_args.args[0]
    assert post.call_args.kwargs["json"]["event"] == "COMMENT"
    dispatch.assert_called_once()
    assert dispatch.call_args.args[0] == "verifier-fix-dispatch.yml"
    inputs = qc.call_args.kwargs["dispatch_inputs"]
    assert inputs["spec_match"] == "MISMATCH"
    assert inputs["feature_implemented"] == "NO"


def test_finalize_verifier_pass_comments_without_fix_dispatch() -> None:
    with (
        patch("src.ci_browser_jobs.complete.sync_builder"),
        patch("src.ci_browser_jobs.complete._complete_check_run"),
        patch(
            "scripts.workflow_runs.recorder.record_quality_check_outcome",
            return_value=True,
        ),
        patch("scripts.workflow_runs.recorder.record_from_env", return_value=True),
        patch(
            "scripts.discovery.run_discovery_agent._extract_filed_issue_urls",
            return_value=[],
        ),
        patch("src.ci_browser_jobs.complete.github_app_auth") as auth,
        patch("src.ci_browser_jobs.complete.httpx.post") as post,
        patch("src.ci_browser_jobs.complete._dispatch_hub") as dispatch,
    ):
        auth.resolve_token.return_value = "tok"
        post.return_value = MagicMock(status_code=200)
        finalize_job(_verifier_job(), agent_status="completed", result_text=_PASS)

    post.assert_called_once()
    assert post.call_args.kwargs["json"]["event"] == "COMMENT"
    dispatch.assert_not_called()


def test_finalize_explore_does_not_post_verifier_comment() -> None:
    job = {
        "id": "job-2",
        "dashboard": {
            "kind": "quality_check",
            "stage": "quality_check",
            "mode": "explore",
            "repository": "your-org/your-website",
            "dispatch_inputs": {"mode": "explore"},
        },
    }
    with (
        patch("src.ci_browser_jobs.complete.sync_builder"),
        patch("src.ci_browser_jobs.complete._complete_check_run"),
        patch(
            "scripts.workflow_runs.recorder.record_quality_check_outcome",
            return_value=True,
        ),
        patch("src.ci_browser_jobs.complete.httpx.post") as post,
        patch("src.ci_browser_jobs.complete._dispatch_hub") as dispatch,
    ):
        finalize_job(job, agent_status="completed", result_text="looks fine")

    post.assert_not_called()
    dispatch.assert_not_called()
