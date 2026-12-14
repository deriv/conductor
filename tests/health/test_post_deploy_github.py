"""Tests for the GitHub post-deploy health probe."""

from __future__ import annotations

from http import HTTPStatus
from unittest.mock import MagicMock, patch

from src.health import post_deploy


def _mock_client(rate_status: int, org_status: int) -> MagicMock:
    rate_resp = MagicMock()
    rate_resp.status_code = rate_status
    rate_resp.raise_for_status = MagicMock()
    rate_resp.json = MagicMock(
        return_value={"rate": {"remaining": 4999, "limit": 5000}}
    )

    org_resp = MagicMock()
    org_resp.status_code = org_status

    client = MagicMock()
    client.get = MagicMock(side_effect=[rate_resp, org_resp])
    client.__enter__ = MagicMock(return_value=client)
    client.__exit__ = MagicMock(return_value=None)
    return client


def test_check_github_mints_per_org_app_token_when_app_configured() -> None:
    """When the App is configured, each org's repo probe uses its own installation token."""
    client = _mock_client(HTTPStatus.OK, HTTPStatus.OK)

    with (
        patch.object(post_deploy.settings, "ALLOWED_GITHUB_ORGS", "your-org"),
        patch.object(
            post_deploy.github_app_auth,
            "resolve_token",
            return_value="minted-token",
        ) as mock_resolve,
        patch.object(post_deploy.httpx, "Client", return_value=client),
    ):
        result = post_deploy.check_github()

    assert result["ok"] is True  # nosec
    mock_resolve.assert_called_with("your-org")
    org_call_headers = client.get.call_args_list[1].kwargs["headers"]
    assert org_call_headers["Authorization"] == "Bearer minted-token"  # nosec


def test_check_github_reports_failure_when_app_not_configured() -> None:
    client = _mock_client(HTTPStatus.OK, HTTPStatus.OK)

    with (
        patch.object(post_deploy.settings, "ALLOWED_GITHUB_ORGS", "your-org"),
        patch.object(post_deploy.github_app_auth, "resolve_token", return_value=None),
        patch.object(post_deploy.httpx, "Client", return_value=client),
    ):
        result = post_deploy.check_github()

    assert result["ok"] is False  # nosec
    assert "GitHub App is not configured" in result["detail"]  # nosec


def test_check_github_reports_failure_for_unreachable_org() -> None:
    client = _mock_client(HTTPStatus.OK, HTTPStatus.FORBIDDEN)

    with (
        patch.object(post_deploy.settings, "ALLOWED_GITHUB_ORGS", "your-org"),
        patch.object(
            post_deploy.github_app_auth,
            "resolve_token",
            return_value="minted-token",
        ),
        patch.object(post_deploy.httpx, "Client", return_value=client),
    ):
        result = post_deploy.check_github()

    assert result["ok"] is False  # nosec
    assert "your-org" in result["detail"]  # nosec


def test_check_code_executor_probes_health_url() -> None:
    resp = MagicMock()
    resp.raise_for_status = MagicMock()
    resp.json = MagicMock(return_value={"status": "ok"})

    with (
        patch.object(
            post_deploy.settings, "CODE_EXECUTOR_URL", "http://code-executor:8001"
        ),
        patch.object(post_deploy.httpx, "get", return_value=resp) as mock_get,
    ):
        result = post_deploy.check_code_executor()

    assert result["ok"] is True  # nosec
    mock_get.assert_called_once()
    assert mock_get.call_args.args[0] == "http://code-executor:8001/health"  # nosec
