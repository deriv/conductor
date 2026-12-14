"""Tests for the two-turn issue-to-PR orchestration (implement + review loop)."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import pytest

from scripts.issue_to_pr import run_issue_to_pr_agent as runner
from scripts.issue_to_pr.preflight import IssueContext

_ISSUE = IssueContext(
    repository="your-org/conductor",
    number=940,
    title="bug",
    body="body",
    state="open",
    html_url="https://github.com/your-org/conductor/issues/940",
    labels=["conductor-fix"],
)


def _patch_session():
    """Patch session lifecycle + auth so only the turn orchestration is exercised."""
    service = runner._get_session_service()
    return (
        patch.object(runner, "set_authorization_context"),
        patch.object(service, "create_session", AsyncMock()),
        patch.object(service, "delete_session", AsyncMock()),
    )


@pytest.mark.asyncio
async def test_pr_created_triggers_review_loop() -> None:
    """When the implementation turn yields a PR URL, the review loop must run."""
    pr_url = "https://github.com/your-org/conductor/pull/941"
    run_turn = AsyncMock(return_value=f"Created PR {pr_url}")
    review_loop = AsyncMock(return_value="Code review loop: 1 cycle(s) run; clean.")

    p_auth, p_create, p_delete = _patch_session()
    with (
        p_auth,
        p_create,
        p_delete,
        patch.object(runner, "_run_turn", run_turn),
        patch(
            "scripts.issue_to_pr.review_loop.run_review_fix_loop",
            review_loop,
        ),
    ):
        result = await runner._run_full_flow_async(_ISSUE, actor="tester")

    review_loop.assert_awaited_once()  # nosec
    kwargs = review_loop.await_args.kwargs
    assert kwargs["pr_number"] == 941  # nosec
    assert kwargs["repository"] == "your-org/conductor"  # nosec
    assert "Code review (review-fix loop)" in result  # nosec
    assert "clean" in result  # nosec


@pytest.mark.asyncio
async def test_no_pr_skips_review_loop() -> None:
    """When no PR was created, the review loop must not run."""
    run_turn = AsyncMock(return_value="Issue already resolved; no PR created.")
    review_loop = AsyncMock()

    p_auth, p_create, p_delete = _patch_session()
    with (
        p_auth,
        p_create,
        p_delete,
        patch.object(runner, "_run_turn", run_turn),
        patch(
            "scripts.issue_to_pr.review_loop.run_review_fix_loop",
            review_loop,
        ),
    ):
        result = await runner._run_full_flow_async(_ISSUE, actor="tester")

    review_loop.assert_not_awaited()  # nosec
    assert result == "Issue already resolved; no PR created."  # nosec


@pytest.mark.asyncio
async def test_non_ui_spec_job_uses_lean_agent() -> None:
    job_result = type(
        "JobResult",
        (),
        {"success": True, "result_text": "done", "job_id": "job-1"},
    )()
    with patch.object(runner, "run_job", return_value=job_result) as run_job:
        result = await runner._run_agent_async(
            "apply backend spec", "tester", non_ui=True
        )

    assert result.result_text == "done"
    assert (
        run_job.call_args.kwargs["force_agent"] == runner.FORCE_AGENT_SPEC_CODER_NON_UI
    )


def test_issue_mode_fails_when_agent_returns_no_pr_url() -> None:
    with (
        patch.object(runner, "fetch_issue_context", return_value=_ISSUE),
        patch.object(
            runner,
            "run_preflight",
            return_value=SimpleNamespace(skip=False, reason=""),
        ),
        patch.object(
            runner,
            "run_job",
            return_value=SimpleNamespace(
                success=True,
                queued=False,
                result_text="Implementation complete.",
                job_id="job-1",
            ),
        ),
        patch.object(runner, "_refresh_token", return_value="fresh-token"),
        patch.object(runner, "_post_issue_comment") as post_comment,
        patch.object(runner, "_write_github_output") as write_output,
        pytest.raises(RuntimeError, match="required pull request URL"),
    ):
        runner._run_issue_mode(
            token="token",
            repository=_ISSUE.repository,
            issue_number_raw=str(_ISSUE.number),
            actor="tester",
            skip_if_pr_exists=True,
        )

    assert "failed" in post_comment.call_args.args[2]
    write_output.assert_any_call("status", "failed")


def test_issue_mode_queues_and_exits() -> None:
    with (
        patch.object(runner, "fetch_issue_context", return_value=_ISSUE),
        patch.object(
            runner,
            "run_preflight",
            return_value=SimpleNamespace(skip=False, reason=""),
        ),
        patch.object(
            runner,
            "run_job",
            return_value=SimpleNamespace(
                success=True, queued=True, result_text="", job_id="job-queued"
            ),
        ),
        patch.object(runner, "_write_github_output") as write_output,
        patch.object(runner, "_post_issue_comment") as post_comment,
    ):
        runner._run_issue_mode(
            token="token",
            repository=_ISSUE.repository,
            issue_number_raw=str(_ISSUE.number),
            actor="tester",
            skip_if_pr_exists=True,
        )

    write_output.assert_any_call("job_id", "job-queued")
    write_output.assert_any_call("queued", "true")
    post_comment.assert_not_called()
