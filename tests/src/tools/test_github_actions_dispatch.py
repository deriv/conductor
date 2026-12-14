"""Unit tests for shared GitHub Actions dispatch toolkit."""

import json
import sys
from http import HTTPStatus
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

import pytest

from src.tools.github_actions_dispatch import GitHubActionsToolkit

_HUB_REPO = "your-org/conductor"
_TOOLKIT = GitHubActionsToolkit(
    agent_label="Issue-to-PR",
    allowed_repo_setting="ISSUE_TO_PR_CODE_REVIEW_HUB_REPO",
)


def _async_client_mock(*, get: MagicMock, post: MagicMock) -> MagicMock:
    client = MagicMock()
    client.get = get
    client.post = post
    async_client = MagicMock()
    async_client.__enter__ = MagicMock(return_value=client)
    async_client.__exit__ = MagicMock(return_value=None)
    return async_client


def test_trigger_github_workflow_resolves_default_branch_when_ref_omitted() -> None:
    repo_response = MagicMock()
    repo_response.status_code = HTTPStatus.OK
    repo_response.json = MagicMock(return_value={"default_branch": "qa"})

    dispatch_response = MagicMock()
    dispatch_response.status_code = HTTPStatus.OK
    dispatch_response.content = (
        b'{"workflow_run_id": 99, "html_url": "https://example.com/99"}'
    )
    dispatch_response.json = MagicMock(
        return_value={"workflow_run_id": 99, "html_url": "https://example.com/99"}
    )

    client = MagicMock()
    client.get = MagicMock(return_value=repo_response)
    client.post = MagicMock(return_value=dispatch_response)

    with (
        patch.object(_TOOLKIT, "validate_repo", return_value=None),
        patch("src.tools.authz._get_access_level", return_value="write"),
        patch(
            "src.tools.github_actions_dispatch.github_app_auth.resolve_token",
            return_value="minted-token",
        ),
        patch(
            "src.tools.github_actions_dispatch.httpx.Client",
            return_value=_async_client_mock(get=client.get, post=client.post),
        ),
    ):
        result = _TOOLKIT.trigger_github_workflow(
            repo=_HUB_REPO,
            workflow_id="ai-code-pr-review-dispatch.yml",
            inputs={"repository": _HUB_REPO, "pr_number": "1"},
        )

    assert "run_id" in result  # nosec
    client.get.assert_called_once()
    client.post.assert_called_once()
    assert client.post.call_args.kwargs["json"]["ref"] == "qa"  # nosec


def test_trigger_github_workflow_uses_explicit_ref_without_repo_lookup() -> None:
    dispatch_response = MagicMock()
    dispatch_response.status_code = HTTPStatus.OK
    dispatch_response.content = b'{"workflow_run_id": 1}'
    dispatch_response.json = MagicMock(return_value={"workflow_run_id": 1})

    client = MagicMock()
    client.get = MagicMock()
    client.post = MagicMock(return_value=dispatch_response)

    with (
        patch.object(_TOOLKIT, "validate_repo", return_value=None),
        patch("src.tools.authz._get_access_level", return_value="write"),
        patch(
            "src.tools.github_actions_dispatch.github_app_auth.resolve_token",
            return_value="minted-token",
        ),
        patch(
            "src.tools.github_actions_dispatch.httpx.Client",
            return_value=_async_client_mock(get=client.get, post=client.post),
        ),
    ):
        _TOOLKIT.trigger_github_workflow(
            repo=_HUB_REPO,
            workflow_id="deploy.yml",
            ref="release",
            inputs={},
        )

    client.get.assert_not_called()
    assert client.post.call_args.kwargs["json"]["ref"] == "release"  # nosec


def test_trigger_github_workflow_parses_stringified_inputs() -> None:
    """Models often emit nested dict args as a JSON string; GitHub needs an object."""
    dispatch_response = MagicMock()
    dispatch_response.status_code = HTTPStatus.OK
    dispatch_response.content = b'{"workflow_run_id": 1}'
    dispatch_response.json = MagicMock(return_value={"workflow_run_id": 1})
    post = MagicMock(return_value=dispatch_response)

    with (
        patch.object(_TOOLKIT, "validate_repo", return_value=None),
        patch("src.tools.authz._get_access_level", return_value="write"),
        patch(
            "src.tools.github_actions_dispatch.github_app_auth.resolve_token",
            return_value="minted-token",
        ),
        patch(
            "src.tools.github_actions_dispatch.httpx.Client",
            return_value=_async_client_mock(get=MagicMock(), post=post),
        ),
    ):
        result = _TOOLKIT.trigger_github_workflow(
            repo=_HUB_REPO,
            workflow_id="static-qa.yml",
            ref="main",
            inputs='{"suite": "full"}',  # type: ignore[arg-type]
        )

    assert "run_id" in result  # nosec
    assert post.call_args.kwargs["json"]["inputs"] == {"suite": "full"}  # nosec


def test_trigger_github_workflow_rejects_invalid_inputs_string() -> None:
    post = MagicMock()
    with (
        patch.object(_TOOLKIT, "validate_repo", return_value=None),
        patch("src.tools.authz._get_access_level", return_value="write"),
        patch(
            "src.tools.github_actions_dispatch.github_app_auth.resolve_token",
            return_value="minted-token",
        ),
        patch(
            "src.tools.github_actions_dispatch.httpx.Client",
            return_value=_async_client_mock(get=MagicMock(), post=post),
        ),
    ):
        result = _TOOLKIT.trigger_github_workflow(
            repo=_HUB_REPO,
            workflow_id="static-qa.yml",
            ref="main",
            inputs="not-json",  # type: ignore[arg-type]
        )

    assert result.startswith("Error:")  # nosec
    post.assert_not_called()


def test_wait_for_completion_retries_transient_http_error() -> None:
    """A transient 502 must not abort the wait; polling continues to completion."""
    bad_response = MagicMock()
    bad_response.raise_for_status = MagicMock(
        side_effect=httpx.HTTPStatusError(
            "bad gateway",
            request=httpx.Request("GET", "https://api.github.com"),
            response=httpx.Response(HTTPStatus.BAD_GATEWAY),
        )
    )

    done_response = MagicMock()
    done_response.raise_for_status = MagicMock()
    done_response.json = MagicMock(
        return_value={"status": "completed", "conclusion": "success"}
    )

    client = MagicMock()
    client.get = MagicMock(side_effect=[bad_response, done_response])

    with (
        patch.object(_TOOLKIT, "validate_repo", return_value=None),
        patch(
            "src.tools.github_actions_dispatch.github_app_auth.resolve_token",
            return_value="minted-token",
        ),
        patch("src.tools.github_actions_dispatch.time.sleep", MagicMock()),
        patch(
            "src.tools.github_actions_dispatch.httpx.Client",
            return_value=_async_client_mock(get=client.get, post=MagicMock()),
        ),
    ):
        result = _TOOLKIT.wait_for_workflow_completion(
            repo=_HUB_REPO,
            run_id="123",
        )

    assert '"conclusion": "success"' in result  # nosec
    assert client.get.call_count == 2  # nosec — retried after the 502


def test_list_newer_workflow_runs_filters_and_sorts() -> None:
    """Only runs created after the tracked run are returned, newest first."""
    tracked_response = MagicMock()
    tracked_response.raise_for_status = MagicMock()
    tracked_response.json = MagicMock(
        return_value={
            "id": 100,
            "workflow_id": 55,
            "head_branch": "main",
            "created_at": "2026-08-12T10:00:00Z",
            "event": "workflow_dispatch",
            "status": "completed",
            "conclusion": "cancelled",
            "html_url": "https://github.com/o/r/actions/runs/100",
        }
    )

    list_response = MagicMock()
    list_response.raise_for_status = MagicMock()
    list_response.json = MagicMock(
        return_value={
            "workflow_runs": [
                {
                    "id": 100,
                    "created_at": "2026-08-12T10:00:00Z",
                    "status": "completed",
                    "conclusion": "cancelled",
                    "html_url": "https://github.com/o/r/actions/runs/100",
                    "event": "workflow_dispatch",
                    "name": "Tests",
                },
                {
                    "id": 90,
                    "created_at": "2026-08-12T09:00:00Z",
                    "status": "completed",
                    "conclusion": "success",
                    "html_url": "https://github.com/o/r/actions/runs/90",
                    "event": "workflow_dispatch",
                    "name": "Tests",
                },
                {
                    "id": 110,
                    "created_at": "2026-08-12T10:01:00Z",
                    "status": "in_progress",
                    "conclusion": None,
                    "html_url": "https://github.com/o/r/actions/runs/110",
                    "event": "workflow_dispatch",
                    "name": "Tests",
                },
                {
                    "id": 120,
                    "created_at": "2026-08-12T10:02:00Z",
                    "status": "queued",
                    "conclusion": None,
                    "html_url": "https://github.com/o/r/actions/runs/120",
                    "event": "workflow_dispatch",
                    "name": "Tests",
                },
            ]
        }
    )

    client = MagicMock()
    client.get = MagicMock(side_effect=[tracked_response, list_response])

    with (
        patch.object(_TOOLKIT, "validate_repo", return_value=None),
        patch(
            "src.tools.github_actions_dispatch.github_app_auth.resolve_token",
            return_value="minted-token",
        ),
        patch(
            "src.tools.github_actions_dispatch.httpx.Client",
            return_value=_async_client_mock(get=client.get, post=MagicMock()),
        ),
    ):
        result = _TOOLKIT.list_newer_workflow_runs(repo=_HUB_REPO, run_id="100")

    payload = json.loads(result)
    assert payload["original_run_id"] == "100"  # nosec
    assert payload["original_conclusion"] == "cancelled"  # nosec
    assert [r["run_id"] for r in payload["newer_runs"]] == ["120", "110"]  # nosec
    assert "newer_run_id" not in payload  # nosec — agent chooses
    assert client.get.call_args_list[1].kwargs["params"]["branch"] == "main"  # nosec
    assert "event" not in client.get.call_args_list[1].kwargs["params"]  # nosec


def test_list_newer_workflow_runs_empty_when_nothing_newer() -> None:
    tracked_response = MagicMock()
    tracked_response.raise_for_status = MagicMock()
    tracked_response.json = MagicMock(
        return_value={
            "id": 100,
            "workflow_id": 55,
            "head_branch": "main",
            "created_at": "2026-08-12T10:00:00Z",
            "event": "workflow_dispatch",
            "status": "completed",
            "conclusion": "cancelled",
            "html_url": "https://github.com/o/r/actions/runs/100",
        }
    )

    list_response = MagicMock()
    list_response.raise_for_status = MagicMock()
    list_response.json = MagicMock(
        return_value={
            "workflow_runs": [
                {
                    "id": 100,
                    "created_at": "2026-08-12T10:00:00Z",
                    "status": "completed",
                    "conclusion": "cancelled",
                    "html_url": "https://github.com/o/r/actions/runs/100",
                    "event": "workflow_dispatch",
                    "name": "Tests",
                }
            ]
        }
    )

    client = MagicMock()
    client.get = MagicMock(side_effect=[tracked_response, list_response])

    with (
        patch.object(_TOOLKIT, "validate_repo", return_value=None),
        patch(
            "src.tools.github_actions_dispatch.github_app_auth.resolve_token",
            return_value="minted-token",
        ),
        patch(
            "src.tools.github_actions_dispatch.httpx.Client",
            return_value=_async_client_mock(get=client.get, post=MagicMock()),
        ),
    ):
        result = _TOOLKIT.list_newer_workflow_runs(repo=_HUB_REPO, run_id="100")

    payload = json.loads(result)
    assert payload["newer_runs"] == []  # nosec


def test_list_newer_workflow_runs_rejects_disallowed_repo() -> None:
    with patch.object(
        _TOOLKIT,
        "validate_repo",
        return_value="Error: This Issue-to-PR GitHub tool is restricted.",
    ):
        result = _TOOLKIT.list_newer_workflow_runs(repo="evil/repo", run_id="100")

    assert result.startswith("Error:")  # nosec


def test_headers_uses_github_app_installation_token() -> None:
    """Mint a per-org GitHub App installation token for the API headers."""
    with patch(
        "src.tools.github_actions_dispatch.github_app_auth.resolve_token",
        return_value="minted-token",
    ) as mock_resolve:
        headers = _TOOLKIT._headers(_HUB_REPO)

    mock_resolve.assert_called_once_with("your-org")
    assert headers["Authorization"] == "Bearer minted-token"  # nosec


def test_headers_raises_when_no_credentials_available() -> None:
    with (
        patch(
            "src.tools.github_actions_dispatch.github_app_auth.resolve_token",
            return_value=None,
        ),
        pytest.raises(ValueError, match="No GitHub credentials available"),
    ):
        _TOOLKIT._headers(_HUB_REPO)
