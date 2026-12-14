"""Unconfigured integrations are skipped; partially configured ones fail."""

from unittest.mock import patch

import pytest

from src.health import post_deploy

_EMPTY = {
    "CORE_AUTOMATION_SUPABASE_URL": "",
    "CORE_AUTOMATION_SUPABASE_API_KEY": "",
    "CODE_EXECUTOR_URL": "",
    "BIGQUERY_PROJECT_ID": "",
    "GO_RULES_PAT": "",
    "GORULES_PROJECT_ID": "",
    "CLICKUP_API_TOKEN": "",
    "MAILISK_API_KEY": "",
    "ENABLE_LANGFUSE": False,
    "ATLAS_TOKEN": "",
    "POSTHOG_API_KEY": "",
    "INCIDENT_IO_API_KEY": "",
    "INCIDENT_IO_MCP_URL": "",
    "CORE_DATADOG_API_KEY": "",
    "CORE_DATADOG_APPLICATION_KEY": "",
    "ALLOWED_GITHUB_ORGS": "",
}

_SKIPPABLE = [
    post_deploy.check_supabase,
    post_deploy.check_code_executor,
    post_deploy.check_bigquery,
    post_deploy.check_gorules,
    post_deploy.check_clickup,
    post_deploy.check_mailisk,
    post_deploy.check_langfuse,
    post_deploy.check_atlas,
    post_deploy.check_posthog,
    post_deploy.check_incident_io,
    post_deploy.check_datadog_core,
    post_deploy.check_github,
]


@pytest.fixture
def nothing_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in _EMPTY.items():
        monkeypatch.setattr(post_deploy.settings, name, value)
    monkeypatch.setattr(post_deploy.github_app_auth, "is_app_configured", lambda: False)


@pytest.mark.parametrize("check", _SKIPPABLE, ids=lambda f: f.__name__)
def test_unconfigured_service_is_skipped(nothing_configured, check) -> None:
    with patch.object(post_deploy.httpx, "get") as http_get:
        result = check()

    assert result["ok"] is True  # nosec
    assert result["detail"] == post_deploy.SKIPPED_DETAIL  # nosec
    http_get.assert_not_called()


def test_partially_configured_service_fails(nothing_configured, monkeypatch) -> None:
    monkeypatch.setattr(post_deploy.settings, "GO_RULES_PAT", "token")

    result = post_deploy.check_gorules()

    assert result["ok"] is False  # nosec
    assert "GORULES_PROJECT_ID" in result["detail"]  # nosec


def test_github_orgs_missing_with_app_configured_fails(
    nothing_configured, monkeypatch
) -> None:
    monkeypatch.setattr(post_deploy.github_app_auth, "is_app_configured", lambda: True)

    result = post_deploy.check_github()

    assert result["ok"] is False  # nosec
    assert "ALLOWED_GITHUB_ORGS" in result["detail"]  # nosec


def test_expressvpn_check_is_gone() -> None:
    names = {fn.__name__ for fn in post_deploy._ALL_CHECKS}
    assert "check_expressvpn" not in names  # nosec


def test_default_settings_do_not_half_configure_gorules() -> None:
    """A placeholder default would turn "not configured" into a failure."""
    from src.config.settings import Settings

    assert Settings.model_fields["GORULES_PROJECT_ID"].default == ""  # nosec
