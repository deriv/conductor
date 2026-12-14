"""Tests for credential-memory allow/deny rules and agent-journey identity digests."""

import hashlib

import pytest

from discovery_agent.tools import credential_identity, credential_memory
from discovery_agent.tools.credential_memory import (
    credential_key_forbidden,
    credential_value_invalid,
)


def test_allows_test_account_password_keys() -> None:
    for key in (
        "password",
        "client_password",
        "partner_password",
        "partner_password",
        "TEST_PASSWORD",
        "test_passwd",
    ):
        assert credential_key_forbidden(key) is None  # nosec


def test_allows_non_secret_context_keys() -> None:
    for key in (
        "client_email",
        "username",
        "target_url",
        "staging_url",
        "environment",
        "branch_name",
        "otp_account",
    ):
        assert credential_key_forbidden(key) is None  # nosec


def test_rejects_short_or_whitespace_password_values() -> None:
    for value in (" ", "short", "  seven  "):
        assert credential_value_invalid("client_password", value) is not None

    assert credential_value_invalid("client_password", "long-enough") is None
    assert credential_value_invalid("username", "x") is None


def test_save_credential_rejects_short_password_before_storage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    called = False

    def mutate_credentials(_mutate):
        nonlocal called
        called = True

    monkeypatch.setattr(
        credential_memory,
        "_mutate_credentials_direct",
        mutate_credentials,
    )

    result = credential_memory.save_credential(
        "client_password",
        "short",
        object(),
    )

    assert result["error"] == "invalid_value"
    assert called is False


def test_rejects_api_keys_and_tokens() -> None:
    for key in (
        "MAILISK_API_KEY",
        "TESTMU_ACCESS_KEY",
        "TESTMU_USERNAME",
        "api_token",
        "api_key",
        "GH_TOKEN",
        "OPENAI_API_KEY",
        "BINANCE_API_SECRET",
        "client_secret",
        "refresh_token",
        "session_token",
    ):
        msg = credential_key_forbidden(key)
        assert msg is not None  # nosec
        assert "API keys" in msg or "test-account" in msg  # nosec


def test_v2_pa_identity_digest_returns_hash_not_email(monkeypatch) -> None:
    email = "approved-client@example.test"
    monkeypatch.setattr(
        credential_identity,
        "_get_credentials_direct",
        lambda: {"test_client_email": email},
    )

    result = credential_identity.get_credential_sha256("test_client_email", object())

    assert result == {
        "key": "test_client_email",
        "sha256": hashlib.sha256(email.encode("utf-8")).hexdigest(),
    }
    assert email not in str(result)


def test_identity_digest_rejects_non_v2_key(monkeypatch) -> None:
    accessed = False

    def get_credentials() -> dict[str, str]:
        nonlocal accessed
        accessed = True
        return {"client_email": "client@example.test"}

    monkeypatch.setattr(
        credential_identity,
        "_get_credentials_direct",
        get_credentials,
    )

    result = credential_identity.get_credential_sha256("client_email", object())

    assert result["error"] == "unsupported_identity_key"
    assert accessed is False


def test_identity_digest_reports_missing_without_value(monkeypatch) -> None:
    monkeypatch.setattr(credential_identity, "_get_credentials_direct", dict)

    result = credential_identity.get_credential_sha256("partner_email", object())

    assert result == {
        "error": "not_found",
        "key": "partner_email",
        "message": ("No stored credential with key 'partner_email'."),
    }
