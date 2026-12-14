"""Startup validation of the Slack bot's authorization settings."""

from __future__ import annotations

import pytest

from slack_app.app import (
    build_authorization_service,
    okta_authorization_configured,
    validate_authorization_settings,
)
from slack_app.clients import OktaClient, StaticUserGroups
from src.config.settings import settings

_OKTA = {
    "OKTA_DOMAIN": "https://example.okta.com",
    "OKTA_API_TOKEN": "token",  # nosec B105
    "OKTA_READ_GROUP": "readers",
    "OKTA_WRITE_GROUP": "writers",
}


@pytest.fixture(autouse=True)
def _blank_auth_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        *_OKTA,
        "SLACK_AUTH_SECRET_KEY",
        "SLACK_BOTS_USER_ID",
        "CONDUCTOR_WRITE_USERS",
        "CONDUCTOR_READ_USERS",
    ):
        monkeypatch.setattr(settings, name, "")


def _set(monkeypatch: pytest.MonkeyPatch, **values: str) -> None:
    for name, value in values.items():
        monkeypatch.setattr(settings, name, value)


def test_nothing_configured_is_allowed() -> None:
    validate_authorization_settings()
    assert okta_authorization_configured() is False  # nosec


def test_full_okta_with_signing_key_is_allowed(monkeypatch) -> None:
    _set(monkeypatch, **_OKTA, SLACK_AUTH_SECRET_KEY="k")
    validate_authorization_settings()
    assert okta_authorization_configured() is True  # nosec


def test_default_group_names_alone_are_not_partial_config(monkeypatch) -> None:
    """The example env file pre-fills group names; that must not block startup."""
    _set(
        monkeypatch,
        OKTA_READ_GROUP="conductor read",
        OKTA_WRITE_GROUP="conductor write",
    )
    validate_authorization_settings()
    assert okta_authorization_configured() is False  # nosec


def test_placeholder_signing_key_is_rejected(monkeypatch) -> None:
    _set(monkeypatch, **_OKTA, SLACK_AUTH_SECRET_KEY="your-secret-key-uuid")
    with pytest.raises(ValueError, match="SLACK_AUTH_SECRET_KEY"):
        validate_authorization_settings()


def test_partial_okta_is_rejected(monkeypatch) -> None:
    _set(monkeypatch, OKTA_DOMAIN=_OKTA["OKTA_DOMAIN"], OKTA_API_TOKEN="t")
    with pytest.raises(ValueError, match="OKTA_READ_GROUP"):
        validate_authorization_settings()
    assert okta_authorization_configured() is False  # nosec


def test_okta_without_signing_key_is_rejected(monkeypatch) -> None:
    _set(monkeypatch, **_OKTA)
    with pytest.raises(ValueError, match="SLACK_AUTH_SECRET_KEY"):
        validate_authorization_settings()


def test_whitelisted_bots_without_signing_key_is_rejected(monkeypatch) -> None:
    _set(monkeypatch, SLACK_BOTS_USER_ID="B0001")
    with pytest.raises(ValueError, match="SLACK_AUTH_SECRET_KEY"):
        validate_authorization_settings()


def test_user_lists_without_signing_key_are_rejected(monkeypatch) -> None:
    _set(monkeypatch, CONDUCTOR_WRITE_USERS="dev@example.com")
    with pytest.raises(ValueError, match="SLACK_AUTH_SECRET_KEY"):
        validate_authorization_settings()


def test_user_lists_with_signing_key_are_allowed(monkeypatch) -> None:
    _set(
        monkeypatch, CONDUCTOR_WRITE_USERS="dev@example.com", SLACK_AUTH_SECRET_KEY="k"
    )
    validate_authorization_settings()


def test_no_source_configured_builds_no_service() -> None:
    assert build_authorization_service() is None  # nosec


def test_user_lists_build_static_service(monkeypatch) -> None:
    _set(
        monkeypatch,
        CONDUCTOR_WRITE_USERS="Dev@Example.com",
        CONDUCTOR_READ_USERS="viewer@example.com",
    )
    service = build_authorization_service()
    assert service is not None  # nosec
    assert isinstance(service.group_lookup, StaticUserGroups)  # nosec

    ok, _, meta = service.check_user_authorization("dev@example.com")
    assert ok and meta["access_level"] == "write"  # nosec

    ok, _, meta = service.check_user_authorization("viewer@example.com")
    assert ok and meta["access_level"] == "read"  # nosec

    ok, _, meta = service.check_user_authorization("stranger@example.com")
    assert meta["access_level"] == "access_request"  # nosec


def test_okta_takes_precedence_over_user_lists(monkeypatch) -> None:
    _set(monkeypatch, **_OKTA, CONDUCTOR_WRITE_USERS="dev@example.com")
    service = build_authorization_service()
    assert service is not None  # nosec
    assert isinstance(service.group_lookup, OktaClient)  # nosec
    assert service.write_group_name == _OKTA["OKTA_WRITE_GROUP"]  # nosec
