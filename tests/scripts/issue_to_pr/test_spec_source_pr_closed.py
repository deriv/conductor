"""A merged or abandoned feature PR ends the dispatch as a skip, not a failure."""

from __future__ import annotations

from unittest.mock import patch

from scripts.issue_to_pr import run_issue_to_pr_agent as runner
from scripts.issue_to_pr.spec_context import SpecSourcePullRequestClosed

REPO = "your-org/your-app"


def test_closed_source_pr_skips_instead_of_failing_the_job(monkeypatch) -> None:
    monkeypatch.setenv("GH_TOKEN", "token")
    monkeypatch.setenv("ISSUE_TO_PR_CI_MODE", "true")
    monkeypatch.setenv("REPOSITORY", REPO)
    monkeypatch.setenv("FEATURE_PATH", "openspec/changes/align-home")
    monkeypatch.setenv("SOURCE_PR_NUMBER", "12")
    outputs: dict[str, str] = {}
    closed = SpecSourcePullRequestClosed(
        "Source PR #12 is merged, so there is no open feature branch left to "
        "apply this OpenSpec change to."
    )

    with (
        patch.object(runner, "fetch_spec_context", side_effect=closed),
        patch.object(runner, "_post_pull_request_comment") as post_comment,
        patch.object(
            runner,
            "_write_github_output",
            side_effect=lambda key, value: outputs.__setitem__(key, value),
        ),
        patch.object(runner, "_run_spec_mode") as run_spec,
    ):
        runner.main()

    run_spec.assert_not_called()
    assert outputs["status"] == "skipped"
    assert "is merged" in outputs["skip_reason"]
    assert "skipped" in post_comment.call_args.args[3]
