"""A spec-to-PR run outlives its token, so post-run GitHub calls must re-mint.

The workflow mints `GH_TOKEN` before the agent starts and GitHub expires it after
~1 hour, while the job allows 6 hours — so the comment posted when the agent
finally returns used to fail with 401 Unauthorized.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from scripts.issue_to_pr import run_issue_to_pr_agent as runner
from scripts.issue_to_pr.spec_context import PullRequestContext, SpecContext

# The runners mint through this shared singleton, so patching it here covers
# both the issue-to-PR and issue-to-spec call sites.
from src.github_app.auth import GitHubAppConfigError, github_app

REPO = "your-org/your-app"
STALE = "ghs_expired_after_one_hour"
FRESH = "ghs_freshly_minted"
PR_URL = f"https://github.com/{REPO}/pull/735"


def _spec() -> SpecContext:
    return SpecContext(
        repository=REPO,
        feature_path="openspec/changes/align-home",
        spec_path="openspec/changes/align-home/specs/home/spec.md",
        spec_content="# spec",
        artifacts=(),
        spec_diff="",
        file_status="added",
        source_pr=PullRequestContext(
            repository=REPO,
            number=734,
            title="Spec: align home",
            body="Relates to #700",
            state="closed",
            merged=True,
            html_url=f"https://github.com/{REPO}/pull/734",
            merge_commit_sha="abc123",
            base_ref="master",
            head_ref="spec/align-home",
            author="conductor-bot",
        ),
    )


def test_refresh_token_mints_a_new_installation_token() -> None:
    with patch.object(github_app, "get_token_for_repo", return_value=FRESH):
        assert runner._refresh_token(REPO, STALE) == FRESH


def test_refresh_token_falls_back_when_app_is_not_configured() -> None:
    with patch.object(
        github_app,
        "get_token_for_repo",
        side_effect=GitHubAppConfigError("no app credentials"),
    ):
        assert runner._refresh_token(REPO, STALE) == STALE


def test_spec_mode_comments_with_a_refreshed_token() -> None:
    posted: list[str] = []

    with (
        patch.object(runner, "build_spec_automation_prompt", return_value="prompt"),
        patch.object(runner, "_resolve_pipeline_run_id", return_value=""),
        patch.object(runner, "resolve_linked_issue", return_value=None),
        patch.object(
            runner, "_run_agent_async", AsyncMock(return_value=f"Opened {PR_URL}")
        ),
        patch.object(runner, "_assert_feature_pr_completed"),
        patch.object(
            runner, "validate_visual_implementation_pr", return_value={"ok": True}
        ),
        patch.object(runner, "_write_github_output"),
        patch.object(runner, "_record_implementation_on_issue", return_value=None),
        patch.object(github_app, "get_token_for_repo", return_value=FRESH),
        patch.object(
            runner, "_post_comment", side_effect=lambda token, *_: posted.append(token)
        ),
        patch.object(runner, "_ensure_feature_pr_ready"),
    ):
        runner._run_spec_mode(spec=_spec(), token=STALE, actor="tester")

    assert posted, "expected a completion comment on the spec PR"
    assert STALE not in posted, "post-run comment reused the expired workflow token"
    assert posted == [FRESH]


def test_issue_to_spec_completion_comment_uses_a_refreshed_token() -> None:
    """The Propose job runs on the browser queue for up to 24h — far past the 1h token."""
    from scripts.issue_to_pr import run_issue_to_spec_agent as spec_runner
    from scripts.issue_to_pr.preflight import IssueContext
    from scripts.issue_to_pr.spec_classifier import SpecClassification
    from scripts.issue_to_pr.verifier_links import VerifierLinks

    posted: list[str] = []
    issue = IssueContext(
        repository=REPO,
        number=851,
        title="Align home",
        body="Please align the home page",
        state="open",
        html_url=f"https://github.com/{REPO}/issues/851",
        labels=["create-spec"],
        default_branch="master",
    )
    classification = SpecClassification(
        should_create_spec=True,
        confidence=0.95,
        reason="spec-worthy",
        suggested_change_name="align-home",
    )

    with (
        patch.dict(
            os.environ,
            {"GH_TOKEN": STALE, "REPOSITORY": REPO, "ISSUE_NUMBER": "851"},
            clear=False,
        ),
        patch.object(spec_runner, "is_ci_mode", return_value=True),
        patch.object(spec_runner, "_resolve_pipeline_run_id", return_value=""),
        patch.object(spec_runner, "_write_github_output"),
        patch.object(spec_runner, "_record_stage"),
        patch.object(spec_runner, "fetch_issue_context", return_value=issue),
        patch.object(spec_runner, "post_running_comment"),
        patch.object(spec_runner, "open_pr_url_for_issue", return_value=None),
        patch.object(
            spec_runner,
            "classify_issue_for_spec",
            AsyncMock(return_value=classification),
        ),
        patch.object(
            spec_runner,
            "_run_propose_flow_async",
            AsyncMock(return_value=f"Opened {PR_URL}"),
        ),
        patch.object(
            spec_runner,
            "_record_spec_links",
            return_value=VerifierLinks(spec_pr=PR_URL),
        ),
        patch.object(spec_runner, "_ensure_spec_pr_draft"),
        patch.object(github_app, "get_token_for_repo", return_value=FRESH),
        patch.object(
            spec_runner,
            "_post_issue_comment",
            side_effect=lambda token, *_: posted.append(token),
        ),
    ):
        spec_runner.main()

    assert posted == [FRESH], "post-run comment reused the expired workflow token"


def test_spec_mode_failure_comment_uses_a_refreshed_token() -> None:
    posted: list[str] = []

    with (
        patch.object(runner, "build_spec_automation_prompt", return_value="prompt"),
        patch.object(runner, "_resolve_pipeline_run_id", return_value=""),
        patch.object(runner, "resolve_linked_issue", return_value=None),
        patch.object(
            runner,
            "_run_agent_async",
            AsyncMock(side_effect=RuntimeError("agent run failed")),
        ),
        patch.object(github_app, "get_token_for_repo", return_value=FRESH),
        patch.object(
            runner, "_post_comment", side_effect=lambda token, *_: posted.append(token)
        ),
    ):
        try:
            runner._run_spec_mode(spec=_spec(), token=STALE, actor="tester")
        except RuntimeError:
            pass

    assert posted == [FRESH]
