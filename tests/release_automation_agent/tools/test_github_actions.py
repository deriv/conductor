"""Unit tests for Release Automation GitHub Actions tools."""

from unittest.mock import MagicMock, patch

import pytest

from release_automation_agent.tools import github_actions
from src.config.settings import Settings
from src.tools import github_actions_dispatch

_ALLOWED_REPO = "your-org/home-app,your-org/your-api-repo,your-org/your-mobile-app,your-org/your-secondary-app,your-org/your-tooling-repo,your-org/your-repo"
_REJECTED_REPO = "your-org/another-repo"


class TestRepoValidation:
    """Tests for Release Automation GitHub repository allowlist validation."""

    def test_allowed_repo_default_is_empty(self) -> None:
        """Default is empty so operators configure their own allowlist via env var."""
        field = Settings.model_fields["RELEASE_AUTOMATION_ALLOWED_REPO"]

        assert field.default == ""  # nosec — configure via env var

    def test_validate_repo_allows_configured_repo_case_insensitively(self) -> None:
        """The configured repository should pass validation regardless of casing."""
        with patch.object(
            github_actions.settings,
            "RELEASE_AUTOMATION_ALLOWED_REPO",
            _ALLOWED_REPO,
        ):
            assert github_actions._validate_repo("Your-Org/Home-App") is None  # nosec

    def test_validate_repo_rejects_unconfigured_repo(self) -> None:
        """Repositories outside the allowlist should be rejected before API calls."""
        with patch.object(
            github_actions.settings,
            "RELEASE_AUTOMATION_ALLOWED_REPO",
            _ALLOWED_REPO,
        ):
            result = github_actions._validate_repo(_REJECTED_REPO)

        assert result is not None  # nosec
        assert "restricted to" in result  # nosec
        for repo in _ALLOWED_REPO.split(","):
            assert repo.strip() in result  # nosec
        assert _REJECTED_REPO in result  # nosec


class TestTruncateJobLogForLlm:
    """Tail-preferring truncation keeps test summaries at the end of long logs."""

    def test_short_text_unchanged(self) -> None:
        text = "line1\nline2\n"
        assert github_actions._truncate_job_log_for_llm(text, 100) == text  # nosec

    def test_long_text_keeps_suffix(self) -> None:
        tail = "Z" * 80
        text = "A" * 500 + tail
        cap = 250
        out = github_actions._truncate_job_log_for_llm(text, cap)
        assert "omitted from the start" in out  # nosec
        assert out.endswith(tail)  # nosec
        assert len(out) == cap  # nosec

    def test_tiny_max_chars_is_suffix_only(self) -> None:
        """Small caps cannot fit the notice; must still prefer the log end, not the start."""
        text = "HEAD" * 50 + "TAIL_MARKER"
        cap = 24
        out = github_actions._truncate_job_log_for_llm(text, cap)
        assert out == text[-cap:]  # nosec
        assert "TAIL_MARKER" in out  # nosec


@pytest.mark.asyncio
async def test_fetch_workflow_run_jobs_stops_at_max_pages() -> None:
    """Repeated full pages must not cause unbounded requests (CWE-835)."""
    resp = MagicMock()
    resp.raise_for_status = MagicMock()
    resp.json = MagicMock(
        return_value={"jobs": [{"id": i, "name": f"job-{i}"} for i in range(100)]}
    )
    client = MagicMock()
    client.get = MagicMock(return_value=resp)

    with patch.object(
        github_actions_dispatch.github_app_auth,
        "resolve_token",
        return_value="ghs_test_token",
    ):
        jobs = github_actions._fetch_workflow_run_jobs(client, "owner/repo", "12345")

    assert (
        client.get.call_count
        == github_actions.settings.RELEASE_AUTOMATION_GITHUB_JOBS_MAX_PAGINATION_PAGES
    )  # nosec
    assert (
        len(jobs)
        == github_actions.settings.RELEASE_AUTOMATION_GITHUB_JOBS_MAX_PAGINATION_PAGES
        * github_actions.settings.RELEASE_AUTOMATION_GITHUB_JOBS_PER_PAGE
    )  # nosec


@pytest.mark.asyncio
async def test_fetch_workflow_run_jobs_single_page() -> None:
    """Fewer than RELEASE_AUTOMATION_GITHUB_JOBS_PER_PAGE jobs should fetch one page."""
    resp = MagicMock()
    resp.raise_for_status = MagicMock()
    resp.json = MagicMock(return_value={"jobs": [{"id": 1, "name": "only"}]})
    client = MagicMock()
    client.get = MagicMock(return_value=resp)

    with patch.object(
        github_actions_dispatch.github_app_auth,
        "resolve_token",
        return_value="ghs_test_token",
    ):
        jobs = github_actions._fetch_workflow_run_jobs(client, "o/r", "1")

    assert client.get.call_count == 1  # nosec
    assert len(jobs) == 1  # nosec


@pytest.mark.parametrize(
    ("tool_name", "kwargs"),
    [
        (
            "trigger_github_workflow",
            {"workflow_id": "deploy.yml", "ref": "master", "inputs": {}},
        ),
        ("wait_for_workflow_completion", {"run_id": "123"}),
        ("list_newer_workflow_runs", {"run_id": "123"}),
        ("get_workflow_run_output", {"run_id": "123"}),
        ("list_repo_workflows", {}),
        ("get_repo_workflow_inputs", {"workflow_id": "deploy.yml", "ref": "master"}),
    ],
)
@pytest.mark.asyncio
async def test_github_tools_fail_for_rejected_repos_before_api_calls(
    tool_name: str,
    kwargs: dict[str, object],
) -> None:
    """Every GitHub tool must reject non-approved repos before API calls."""
    mock_async_client = MagicMock()
    tool = getattr(github_actions, tool_name)

    with (
        patch.object(
            github_actions.settings,
            "RELEASE_AUTOMATION_ALLOWED_REPO",
            _ALLOWED_REPO,
        ),
        patch("src.tools.authz._get_access_level", return_value="write"),
        patch.object(
            github_actions_dispatch.httpx,
            "Client",
            return_value=mock_async_client,
        ) as mock_async_client_class,
    ):
        result = tool(repo=_REJECTED_REPO, **kwargs)

    assert result.startswith("Error: This Release Automation GitHub tool is restricted")  # nosec
    for repo in _ALLOWED_REPO.split(","):
        assert repo.strip() in result  # nosec
    assert _REJECTED_REPO in result  # nosec
    mock_async_client_class.assert_not_called()
