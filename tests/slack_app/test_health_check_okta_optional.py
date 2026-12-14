"""The post-deploy health check treats Okta as optional."""

from unittest.mock import MagicMock

import httpx
import pytest

from slack_app.clients.adk_client import ADKClient
from src.config.settings import settings


def _client() -> ADKClient:
    client = ADKClient(
        base_url="http://adk-server:8000",
        app_name="slack_orchestrator",
        internal_service_token="token",  # nosec B106
    )
    # ADK server unreachable → the report stops after the Slack-side checks.
    client._session_client = MagicMock()
    client._session_client.get.side_effect = httpx.ConnectError("down")
    return client


def _okta_check(report: dict) -> dict:
    return next(c for c in report["checks"] if c["name"] == "okta")


def test_okta_unconfigured_is_reported_ok(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "OKTA_DOMAIN", "")
    monkeypatch.setattr(settings, "OKTA_API_TOKEN", "")
    client = _client()

    check = _okta_check(client.run_health_check())

    assert check["ok"] is True  # nosec
    assert check["detail"] == "skipped (not configured)"  # nosec
    # Only the ADK /health probe ran; Okta was not called.
    assert client._session_client.get.call_count == 1  # nosec


def test_partial_okta_config_is_reported_failing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "OKTA_DOMAIN", "https://example.okta.com")
    monkeypatch.setattr(settings, "OKTA_API_TOKEN", "")

    check = _okta_check(_client().run_health_check())

    assert check["ok"] is False  # nosec
    assert "OKTA_API_TOKEN" in check["detail"]  # nosec
