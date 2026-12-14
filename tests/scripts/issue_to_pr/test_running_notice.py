"""Start-of-run issue comments for Issue-to-Spec, Spec-to-PR, and Verifier."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

from scripts.issue_to_pr import run_issue_to_pr_agent as impl_runner
from scripts.issue_to_pr import run_issue_to_spec_agent as spec_runner
from scripts.issue_to_pr.preflight import IssueContext
from scripts.issue_to_pr.running_notice import (
    build_running_comment,
    post_running_comment,
)
from scripts.issue_to_pr.spec_classifier import SpecClassification
from scripts.issue_to_pr.spec_context import (
    PullRequestContext,
    SpecContext,
    SpecKitArtifact,
)


def test_running_comment_names_the_stage_and_links_the_run(
    monkeypatch,
) -> None:
    monkeypatch.setenv("GITHUB_SERVER_URL", "https://github.com")
    monkeypatch.setenv("GITHUB_REPOSITORY", "your-org/conductor")
    monkeypatch.setenv("GITHUB_RUN_ID", "99")

    body = build_running_comment("issue_to_spec")

    assert body.startswith("**Conductor Issue-to-Spec** — running")
    assert "Issue-to-Spec is running for this issue." in body
    assert (
        "[View workflow run](https://github.com/your-org/conductor/actions/runs/99)"
        in body
    )


def test_explicit_run_url_wins_over_the_current_actions_run() -> None:
    body = build_running_comment(
        "verifier",
        run_url="https://github.com/your-org/your-repo/actions/runs/1",
    )
    assert "**Conductor Verifier**" in body
    assert "your-org/your-repo/actions/runs/1" in body


def test_post_running_comment_posts_to_the_issue() -> None:
    response = MagicMock()
    response.raise_for_status = MagicMock()
    client = MagicMock()
    client.post.return_value = response
    client.__enter__.return_value = client
    client.__exit__.return_value = False

    with patch("scripts.issue_to_pr.running_notice.httpx.Client", return_value=client):
        post_running_comment("tok", "your-org/demo", 7, "spec_to_pr")

    client.post.assert_called_once()
    url, kwargs = client.post.call_args.args[0], client.post.call_args.kwargs
    assert url == "https://api.github.com/repos/your-org/demo/issues/7/comments"
    assert kwargs["headers"]["Authorization"] == "Bearer tok"
    assert "Spec-to-PR is running" in kwargs["json"]["body"]


def test_post_running_comment_rejects_unsafe_repository() -> None:
    with patch("scripts.issue_to_pr.running_notice.httpx.Client") as client:
        post_running_comment("tok", "your-org/../other", 7, "verifier")
        post_running_comment("tok", "not a repo", 7, "verifier")
        post_running_comment("tok", "your-org/demo", 0, "verifier")
    client.assert_not_called()


def test_post_running_comment_failure_is_swallowed() -> None:
    with patch(
        "scripts.issue_to_pr.running_notice.httpx.Client",
        side_effect=RuntimeError("api down"),
    ):
        post_running_comment("tok", "your-org/demo", 7, "issue_to_spec")


def test_issue_to_spec_posts_running_comment_when_the_run_starts(
    monkeypatch,
) -> None:
    monkeypatch.setenv("GH_TOKEN", "t")
    monkeypatch.setenv("ISSUE_TO_PR_CI_MODE", "true")
    monkeypatch.setenv("REPOSITORY", "your-org/your-app")
    monkeypatch.setenv("ISSUE_NUMBER", "7")
    monkeypatch.setenv("SKIP_IF_PR_EXISTS", "false")
    issue = IssueContext(
        repository="your-org/your-app",
        number=7,
        title="Align home page with live",
        body="The header spacing differs from production.",
        state="open",
        html_url="https://github.com/your-org/your-app/issues/7",
        labels=["create-spec"],
        default_branch="master",
    )
    posted: list[str] = []
    classification = SpecClassification(
        should_create_spec=False,
        confidence=0.9,
        reason="Not actionable: this is a question.",
        suggested_change_name="",
    )
    with (
        patch.object(spec_runner, "fetch_issue_context", return_value=issue),
        patch.object(
            spec_runner,
            "classify_issue_for_spec",
            AsyncMock(return_value=classification),
        ),
        patch.object(spec_runner, "post_running_comment") as notice,
        patch.object(
            spec_runner,
            "_post_issue_comment",
            side_effect=lambda _t, _i, body: posted.append(body),
        ),
        patch.object(spec_runner, "_record_stage"),
        patch.object(spec_runner, "_write_github_output"),
    ):
        spec_runner.main()

    notice.assert_called_once_with("t", issue.repository, 7, "issue_to_spec")
    assert posted and "no spec created" in posted[0].lower()


def test_spec_to_pr_posts_running_comment_on_the_linked_issue(monkeypatch) -> None:
    monkeypatch.setattr(
        "scripts.issue_to_pr.run_issue_to_pr_agent.settings.FIGMA_ACCESS_TOKEN",
        "",
    )
    spec = SpecContext(
        repository="your-org/your-app",
        feature_path="openspec/changes/align-home",
        spec_path="openspec/changes/align-home/proposal.md",
        spec_content="Align Home to Figma",
        artifacts=(
            SpecKitArtifact(
                "openspec/changes/align-home/proposal.md", "Align Home to Figma", True
            ),
        ),
        spec_diff="",
        file_status="added",
        source_pr=PullRequestContext(
            repository="your-org/your-app",
            number=12,
            title="Align Home",
            body="",
            state="closed",
            merged=True,
            html_url="https://github.com/your-org/your-app/pull/12",
            merge_commit_sha="source-sha",
            base_ref="master",
            head_ref="spec/align-home",
            author="conductor-bot",
        ),
        default_branch="master",
    )
    with (
        patch.object(impl_runner, "resolve_linked_issue", return_value=7),
        patch.object(impl_runner, "post_running_comment") as notice,
        patch.object(
            impl_runner,
            "_run_agent_async",
            AsyncMock(
                return_value="Created https://github.com/your-org/your-app/pull/34"
            ),
        ),
        patch.object(impl_runner, "_assert_feature_pr_completed"),
        patch.object(
            impl_runner,
            "validate_visual_implementation_pr",
            return_value={"ok": True, "required": False, "errors": []},
        ),
        patch.object(impl_runner, "_post_pull_request_comment"),
        patch.object(impl_runner, "_record_implementation_on_issue", return_value=7),
        patch.object(impl_runner, "_write_github_output"),
        patch.object(impl_runner, "record_from_env"),
        patch.object(impl_runner, "_ensure_feature_pr_ready"),
    ):
        impl_runner._run_spec_mode(spec=spec, token="token", actor="github-actions")

    notice.assert_called_once_with("token", "your-org/your-app", 7, "spec_to_pr")
