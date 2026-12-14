"""Unit tests for the issue-to-PR CI dispatch tool."""

from unittest.mock import MagicMock, patch

from issue_to_pr_agent.tools import dispatch_code_review as dispatch_module

_HUB_REPO = "your-org/conductor"
_RUN_URL = "https://github.com/your-org/conductor/actions/runs/456"


def _dispatch_mock() -> MagicMock:
    return MagicMock(return_value=f'{{"run_id": "456", "url": "{_RUN_URL}"}}')


def _completion_mock(conclusion: str = "success") -> MagicMock:
    return MagicMock(
        return_value=(
            f'{{"run_id": "456", "status": "completed", "conclusion": "{conclusion}", '
            f'"url": "{_RUN_URL}", "created_at": "2026-01-01T00:00:00Z"}}'
        )
    )


class TestTriggerIssueToPrCi:
    def test_waits_and_returns_summary_comment(self) -> None:
        with (
            patch.object(
                dispatch_module._toolkit, "trigger_github_workflow", _dispatch_mock()
            ),
            patch.object(
                dispatch_module._toolkit,
                "wait_for_workflow_completion",
                _completion_mock("success"),
            ),
            patch.object(
                dispatch_module,
                "_fetch_run_result_comment",
                MagicMock(
                    return_value="**Conductor Issue-to-PR** — completed\n\nPull request: https://x/pull/1"
                ),
            ),
        ):
            result = dispatch_module.trigger_issue_to_pr_ci("owner/repo", 7)

        assert "conclusion: success" in result  # nosec
        assert "Pull request: https://x/pull/1" in result  # nosec
        assert _RUN_URL in result  # nosec

    def test_reports_failed_conclusion(self) -> None:
        with (
            patch.object(
                dispatch_module._toolkit, "trigger_github_workflow", _dispatch_mock()
            ),
            patch.object(
                dispatch_module._toolkit,
                "wait_for_workflow_completion",
                _completion_mock("failure"),
            ),
            patch.object(
                dispatch_module,
                "_fetch_run_result_comment",
                MagicMock(return_value=None),
            ),
        ):
            result = dispatch_module.trigger_issue_to_pr_ci("owner/repo", 7)

        assert "conclusion: failure" in result  # nosec
        assert "No summary comment" in result  # nosec

    def test_handles_wait_timeout(self) -> None:
        timeout = MagicMock(
            return_value="Error: Run 456 did not complete within 60 minutes."
        )
        with (
            patch.object(
                dispatch_module._toolkit, "trigger_github_workflow", _dispatch_mock()
            ),
            patch.object(
                dispatch_module._toolkit, "wait_for_workflow_completion", timeout
            ),
        ):
            result = dispatch_module.trigger_issue_to_pr_ci("owner/repo", 7)

        assert "could not be confirmed" in result  # nosec
        assert _RUN_URL in result  # nosec

    def test_omits_ref_so_default_branch_is_resolved(self) -> None:
        trigger = _dispatch_mock()
        with (
            patch.object(
                dispatch_module.settings,
                "ISSUE_TO_PR_CODE_REVIEW_HUB_REPO",
                _HUB_REPO,
            ),
            patch.object(dispatch_module._toolkit, "trigger_github_workflow", trigger),
            patch.object(
                dispatch_module._toolkit,
                "wait_for_workflow_completion",
                _completion_mock(),
            ),
            patch.object(
                dispatch_module,
                "_fetch_run_result_comment",
                MagicMock(return_value=None),
            ),
        ):
            dispatch_module.trigger_issue_to_pr_ci("owner/repo", 7)

        trigger.assert_called_once_with(
            repo=_HUB_REPO,
            workflow_id="ai-issue-to-pr-dispatch.yml",
            inputs={"repository": "owner/repo", "issue_number": "7"},
        )

    def test_passes_through_dispatch_error_string(self) -> None:
        trigger = MagicMock(return_value="Error: GitHub API returned 422")
        with patch.object(dispatch_module._toolkit, "trigger_github_workflow", trigger):
            result = dispatch_module.trigger_issue_to_pr_ci("owner/repo", 99)

        assert result.startswith("Error:")  # nosec
