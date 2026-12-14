"""Spec-to-PR must independently validate visual evidence after its agent opens a PR."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from scripts.issue_to_pr import run_issue_to_pr_agent as runner
from scripts.issue_to_pr.spec_context import (
    PullRequestContext,
    SpecContext,
    SpecKitArtifact,
)
from src.config.settings import settings

REPOSITORY = "your-org/your-app"
IMPLEMENTATION_PR = f"https://github.com/{REPOSITORY}/pull/12"
CHANGE = "openspec/changes/align-home"


def _spec() -> SpecContext:
    return SpecContext(
        repository=REPOSITORY,
        feature_path=CHANGE,
        spec_path=f"{CHANGE}/proposal.md",
        spec_content="Align Home to Figma",
        artifacts=(
            SpecKitArtifact(f"{CHANGE}/proposal.md", "Align Home to Figma", True),
            SpecKitArtifact(f"{CHANGE}/visual-acceptance.yaml", "version: 1"),
        ),
        spec_diff="",
        file_status="added",
        source_pr=PullRequestContext(
            repository=REPOSITORY,
            number=12,
            title="Align Home",
            body="",
            state="open",
            merged=False,
            html_url=f"https://github.com/{REPOSITORY}/pull/12",
            merge_commit_sha="source-sha",
            base_ref="master",
            head_ref="spec/align-home",
            author="conductor-bot",
            head_repository=REPOSITORY,
            head_sha="source-sha",
        ),
        default_branch="master",
    )


def test_spec_to_pr_blocks_failed_independent_visual_gate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "FIGMA_ACCESS_TOKEN", "figd_test_token")
    gate_result = {
        "ok": False,
        "required": True,
        "errors": ["independent screenshot score 0.8000 is below 0.9500"],
    }
    with (
        patch.object(
            runner,
            "_run_agent_async",
            AsyncMock(return_value=f"Created {IMPLEMENTATION_PR}"),
        ),
        patch.object(runner, "_assert_feature_pr_completed"),
        patch.object(
            runner, "validate_visual_implementation_pr", return_value=gate_result
        ) as gate,
        patch.object(runner, "_post_pull_request_comment") as post_comment,
        patch.object(runner, "_ensure_feature_pr_ready") as mark_ready,
    ):
        with pytest.raises(RuntimeError, match="visual acceptance gate failed"):
            runner._run_spec_mode(spec=_spec(), token="token", actor="github-actions")

    gate.assert_called_once_with("token", _spec(), IMPLEMENTATION_PR)
    mark_ready.assert_not_called()
    assert "visual gate failed" in post_comment.call_args.args[3]


def test_spec_to_pr_reports_completion_only_after_visual_gate_passes(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(settings, "FIGMA_ACCESS_TOKEN", "figd_test_token")
    with (
        patch.object(
            runner,
            "_run_agent_async",
            AsyncMock(return_value=f"Created {IMPLEMENTATION_PR}"),
        ),
        patch.object(runner, "_assert_feature_pr_completed"),
        patch.object(
            runner,
            "validate_visual_implementation_pr",
            return_value={"ok": True, "required": True, "errors": []},
        ) as gate,
        patch.object(runner, "_post_pull_request_comment") as post_comment,
        patch.object(runner, "_record_implementation_on_issue", return_value=None),
        patch.object(runner, "_write_github_output"),
        patch.object(runner, "_ensure_feature_pr_ready") as mark_ready,
    ):
        runner._run_spec_mode(spec=_spec(), token="token", actor="github-actions")

    gate.assert_called_once_with("token", _spec(), IMPLEMENTATION_PR)
    mark_ready.assert_called_once_with("token", IMPLEMENTATION_PR)
    assert "completed" in post_comment.call_args.args[3]
    assert f"PR_URL={IMPLEMENTATION_PR}" in capsys.readouterr().out


def test_spec_to_pr_notes_skipped_visual_gate_without_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "FIGMA_ACCESS_TOKEN", "")
    with (
        patch.object(
            runner,
            "_run_agent_async",
            AsyncMock(return_value=f"Created {IMPLEMENTATION_PR}"),
        ),
        patch.object(runner, "_assert_feature_pr_completed"),
        patch.object(
            runner,
            "validate_visual_implementation_pr",
            return_value={
                "ok": True,
                "required": False,
                "errors": [],
                "skipped_reason": "FIGMA_ACCESS_TOKEN is not configured",
            },
        ) as gate,
        patch.object(runner, "_post_pull_request_comment") as post_comment,
        patch.object(runner, "_record_implementation_on_issue", return_value=None),
        patch.object(runner, "_write_github_output"),
        patch.object(runner, "_ensure_feature_pr_ready") as mark_ready,
    ):
        runner._run_spec_mode(spec=_spec(), token="token", actor="github-actions")

    gate.assert_called_once_with("token", _spec(), IMPLEMENTATION_PR)
    mark_ready.assert_called_once_with("token", IMPLEMENTATION_PR)
    comment = post_comment.call_args.args[3]
    assert "completed" in comment
    assert (
        "Visual acceptance gate skipped: FIGMA_ACCESS_TOKEN is not configured"
        in comment
    )


def test_spec_to_pr_completes_when_agent_text_omits_the_feature_pr_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Silent reply text is not failure when the feature PR carries the work."""
    monkeypatch.setattr(settings, "FIGMA_ACCESS_TOKEN", "")
    archived = [
        {
            "filename": "openspec/changes/archive/2026-09-01-align-home/proposal.md",
            "status": "renamed",
        }
    ]
    with (
        patch.object(
            runner,
            "_run_agent_async",
            AsyncMock(return_value="The implementation is complete."),
        ),
        patch.object(runner, "list_pull_request_files", return_value=archived),
        patch.object(
            runner,
            "validate_visual_implementation_pr",
            return_value={"ok": True, "required": False, "errors": []},
        ) as gate,
        patch.object(runner, "_post_pull_request_comment") as post_comment,
        patch.object(runner, "_record_implementation_on_issue", return_value=None),
        patch.object(runner, "_write_github_output"),
        patch.object(runner, "_ensure_feature_pr_ready") as mark_ready,
    ):
        runner._run_spec_mode(spec=_spec(), token="token", actor="github-actions")

    source_pr_url = _spec().source_pr.html_url
    gate.assert_called_once_with("token", _spec(), source_pr_url)
    mark_ready.assert_called_once_with("token", source_pr_url)
    assert "completed" in post_comment.call_args.args[3]


@pytest.mark.parametrize("reply", ["The implementation is complete.", "See {pr}"])
def test_spec_to_pr_fails_when_the_change_was_never_archived(
    monkeypatch: pytest.MonkeyPatch,
    reply: str,
) -> None:
    """An agent that did not finish must fail the job, silent reply or not."""
    monkeypatch.setattr(settings, "FIGMA_ACCESS_TOKEN", "")
    still_active = [{"filename": f"{CHANGE}/proposal.md", "status": "modified"}]
    with (
        patch.object(
            runner,
            "_run_agent_async",
            AsyncMock(return_value=reply.format(pr=IMPLEMENTATION_PR)),
        ),
        patch.object(runner, "list_pull_request_files", return_value=still_active),
        patch.object(runner, "validate_visual_implementation_pr") as gate,
        patch.object(runner, "_post_pull_request_comment") as post_comment,
        patch.object(runner, "_ensure_feature_pr_ready") as mark_ready,
        pytest.raises(RuntimeError, match="is still active"),
    ):
        runner._run_spec_mode(spec=_spec(), token="token", actor="github-actions")

    gate.assert_not_called()
    mark_ready.assert_not_called()
    assert "failed" in post_comment.call_args.args[3]


def test_duplicate_spec_to_pr_outputs_and_records_existing_implementation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    output = tmp_path / "github_output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    duplicate_url = f"https://github.com/{REPOSITORY}/pull/35"

    with (
        patch.object(runner, "_post_pull_request_comment"),
        patch.object(runner, "_post_comment") as post_issue,
        patch.object(runner, "_resolve_pipeline_run_id", return_value="pipeline-1"),
        patch.object(runner, "resolve_linked_issue", return_value=7),
        patch.object(runner, "record_from_env") as record,
        patch.object(runner, "_ensure_feature_pr_ready") as mark_ready,
    ):
        runner._record_spec_skip(
            _spec(),
            f"Duplicate implementation: {duplicate_url}",
            "token",
            existing_pr_url=duplicate_url,
            actor="octocat",
        )

    mark_ready.assert_called_once_with("token", duplicate_url)

    text = output.read_text()
    assert f"pr_url={duplicate_url}" in text
    assert "linked_issue_number=7" in text
    assert "pipeline_run_id=pipeline-1" in text
    assert f"PR_URL={duplicate_url}" in capsys.readouterr().out
    post_issue.assert_called_once()
    assert duplicate_url in post_issue.call_args.args[3]
    assert record.call_args.kwargs["implementation_pr_url"] == duplicate_url
    assert record.call_args.kwargs["artifact_urls"] == [duplicate_url]


def test_feature_pr_completion_rejects_a_second_pr() -> None:
    with pytest.raises(RuntimeError, match="created a second pull request"):
        runner._assert_feature_pr_completed(
            "token",
            _spec(),
            f"https://github.com/{REPOSITORY}/pull/99",
        )


def test_feature_pr_completion_requires_the_change_to_be_archived() -> None:
    files = [
        {
            "filename": f"{CHANGE}/proposal.md",
            "status": "modified",
        }
    ]
    with (
        patch.object(runner, "list_pull_request_files", return_value=files),
        pytest.raises(RuntimeError, match="is still active"),
    ):
        runner._assert_feature_pr_completed("token", _spec(), IMPLEMENTATION_PR)


def test_feature_pr_completion_accepts_archived_change() -> None:
    files = [
        {
            "filename": "openspec/changes/archive/2026-09-01-align-home/proposal.md",
            "status": "renamed",
        }
    ]
    with patch.object(runner, "list_pull_request_files", return_value=files):
        runner._assert_feature_pr_completed("token", _spec(), IMPLEMENTATION_PR)


def test_spec_to_pr_marks_ready_when_agent_fails_after_archive(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with (
        patch.object(
            runner,
            "_run_agent_async",
            AsyncMock(side_effect=RuntimeError("conductor-server is redeploying")),
        ),
        patch.object(runner, "_feature_pr_is_complete", return_value=True),
        patch.object(runner, "_assert_feature_pr_completed"),
        patch.object(
            runner,
            "validate_visual_implementation_pr",
            return_value={"ok": True, "required": False, "errors": []},
        ),
        patch.object(runner, "_post_pull_request_comment") as post_comment,
        patch.object(runner, "_record_implementation_on_issue", return_value=None),
        patch.object(runner, "_write_github_output"),
        patch.object(runner, "_ensure_feature_pr_ready") as mark_ready,
    ):
        runner._run_spec_mode(spec=_spec(), token="token", actor="github-actions")

    mark_ready.assert_called_once_with("token", IMPLEMENTATION_PR)
    assert "completed" in post_comment.call_args.args[3]
    assert f"PR_URL={IMPLEMENTATION_PR}" in capsys.readouterr().out


def test_finalize_if_archived_marks_ready(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("GH_TOKEN", "stale")
    monkeypatch.setenv("REPOSITORY", REPOSITORY)
    monkeypatch.setenv("FEATURE_PATH", CHANGE)
    monkeypatch.setenv("SOURCE_PR_NUMBER", "12")
    spec = _spec()
    with (
        patch.object(runner, "_refresh_token", return_value="fresh"),
        patch.object(
            runner,
            "fetch_spec_context",
            side_effect=runner.SpecChangeAlreadyArchived(
                "already archived", source_pr=spec.source_pr
            ),
        ),
        patch.object(runner, "_ensure_feature_pr_ready") as mark_ready,
    ):
        runner.finalize_if_archived()

    mark_ready.assert_called_once_with("fresh", IMPLEMENTATION_PR)
    assert f"PR_URL={IMPLEMENTATION_PR}" in capsys.readouterr().out


def test_complete_check_run_from_env_patches_github(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("REPOSITORY", REPOSITORY)
    monkeypatch.setenv("CHECK_RUN_ID", "99")
    monkeypatch.setenv("GH_TOKEN", "tok")
    with patch.object(runner.httpx, "patch") as patch_http:
        patch_http.return_value.status_code = 200
        runner._complete_check_run_from_env(
            conclusion="skipped", summary="already implemented"
        )
    patch_http.assert_called_once()
    assert "/check-runs/99" in patch_http.call_args.args[0]
    assert patch_http.call_args.kwargs["json"]["conclusion"] == "skipped"


def test_pr_archive_stop_when_throttles_github_reads() -> None:
    spec = _spec()
    with (
        patch.object(runner, "_refresh_token", return_value="fresh") as refresh,
        patch.object(runner, "_feature_pr_is_complete", return_value=False) as complete,
        patch.object(runner.time, "monotonic", side_effect=[10.0, 20.0, 80.0]),
    ):
        check = runner._pr_archive_stop_when(spec, "stale")
        assert check() is False
        assert check() is False
        assert check() is False
    assert refresh.call_count == 2
    assert complete.call_count == 2
