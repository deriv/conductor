"""Tests for derive_auth_context_from_request in src.adk.auth_context."""

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

# Insert the repo root so 'src.*' imports resolve correctly.
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

# Stub the heavy endpoints module (requires ag_ui which is not installed in the
# test venv) so that src.adk.__init__ can load without error, making
# src.adk.auth_context importable and registered in sys.modules under the full
# dotted path that patch() expects.
sys.modules.setdefault("src.adk.endpoints", MagicMock())

from src.adk.auth_context import derive_auth_context_from_request  # noqa: E402

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_READ_ONLY_AGENTS = ["business_read_only", "slack_orchestrator"]
_WRITE_TOKEN = "super-secret-internal-token"


def _make_request(
    *, headers: dict | None = None, state_email: str = "unknown"
) -> MagicMock:
    request = MagicMock()
    request.headers = headers or {}
    request.cookies = {}
    request.state = SimpleNamespace(user_email=state_email)
    return request


# ---------------------------------------------------------------------------
# Shared fixture
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def patch_settings():
    """Patch settings used inside derive_auth_context_from_request."""
    with patch("src.adk.auth_context.settings") as mock_settings:
        mock_settings.SLACK_AUTH_SECRET_KEY = ""
        mock_settings.ADK_INTERNAL_SERVICE_TOKEN = _WRITE_TOKEN
        mock_settings.OKTA_WRITE_GROUP = "conductor write"
        mock_settings.OKTA_READ_GROUP = "conductor read"
        mock_settings.okta_read_only_agents_list = _READ_ONLY_AGENTS
        yield mock_settings


# ---------------------------------------------------------------------------
# Attempt 1b — internal service token + authContext (the new branch)
# ---------------------------------------------------------------------------


class TestInternalTokenAuthContext:
    """New branch: unsigned authContext trusted when X-Internal-Service-Token is valid."""

    def _call(
        self,
        body: dict,
        *,
        token_valid: bool = True,
        state_email: str = "state@example.com",
    ):
        request = _make_request(
            headers={
                "X-Internal-Service-Token": _WRITE_TOKEN if token_valid else "wrong"
            },
            state_email=state_email,
        )
        with patch(
            "src.adk.auth_context.request_has_valid_internal_token",
            return_value=token_valid,
        ):
            return derive_auth_context_from_request(request, body)

    def test_write_user_gets_write_access(self) -> None:
        """A write-group user with valid internal token must receive access_level='write'."""
        body = {
            "authContext": {
                "user_email": "alice@example.com",
                "access_level": "write",
                "allowed_agents": "all",
                "channel_id": "C123",
            }
        }
        email, level, agents = self._call(body)
        assert email == "alice@example.com"  # nosec
        assert level == "write"  # nosec
        assert agents == "all"  # nosec

    def test_read_user_gets_read_access(self) -> None:
        """A read-group user with valid internal token must receive access_level='read'."""
        body = {
            "authContext": {
                "user_email": "bob@example.com",
                "access_level": "read",
                "allowed_agents": _READ_ONLY_AGENTS,
            }
        }
        email, level, agents = self._call(body)
        assert email == "bob@example.com"  # nosec
        assert level == "read"  # nosec
        assert agents == _READ_ONLY_AGENTS  # nosec

    def test_access_request_only_user_preserved(self) -> None:
        """Users without Conductor groups may carry access_level='access_request'."""
        body = {
            "authContext": {
                "user_email": "new@example.com",
                "access_level": "access_request",
                "allowed_agents": ["slack_orchestrator"],
            }
        }
        email, level, agents = self._call(body)
        assert email == "new@example.com"  # nosec
        assert level == "access_request"  # nosec
        assert agents == ["slack_orchestrator"]  # nosec

    def test_invalid_access_level_clamped_to_read(self) -> None:
        """An injected or unknown access_level must be clamped to 'read'."""
        body = {
            "authContext": {
                "user_email": "bad@example.com",
                "access_level": "admin",
                "allowed_agents": "all",
            }
        }
        _, level, agents = self._call(body)
        assert level == "read"  # nosec
        assert agents == _READ_ONLY_AGENTS  # nosec

    def test_missing_user_email_falls_back_to_state(self) -> None:
        """When authContext omits user_email the request-state email is used."""
        body = {
            "authContext": {
                "access_level": "write",
                "allowed_agents": "all",
            }
        }
        email, level, _ = self._call(body, state_email="state@example.com")
        assert email == "state@example.com"  # nosec
        assert level == "write"  # nosec

    def test_invalid_internal_token_falls_through_to_deny_fallback(self) -> None:
        """A wrong internal token must NOT grant any access via this branch."""
        body = {
            "authContext": {
                "user_email": "attacker@example.com",
                "access_level": "write",
                "allowed_agents": "all",
            }
        }
        _, level, agents = self._call(body, token_valid=False)
        # Fails closed: no JWT, no signed context → deny (not read)
        assert level == "none"  # nosec
        assert agents == []  # nosec

    def test_no_auth_context_body_falls_through_to_deny_fallback(self) -> None:
        """When authContext is absent entirely the deny fallback fires."""
        request = _make_request(
            headers={"X-Internal-Service-Token": _WRITE_TOKEN},
            state_email="nobody@example.com",
        )
        with patch(
            "src.adk.auth_context.request_has_valid_internal_token", return_value=True
        ):
            _, level, agents = derive_auth_context_from_request(request, {})

        # Fails closed: valid internal token but no authContext body → deny
        assert level == "none"  # nosec
        assert agents == []  # nosec


# ---------------------------------------------------------------------------
# Attempt 1 — HMAC-signed authContext takes priority over internal token
# ---------------------------------------------------------------------------


class TestHmacTakesPriorityOverInternalToken:
    """Ensure the HMAC path still fires (and denies) when a signature field is present."""

    def test_signed_payload_with_bad_sig_is_denied_not_trusted_blindly(self) -> None:
        """When 'signature' is present the HMAC branch is used; a bad sig returns deny."""
        request = _make_request(headers={"X-Internal-Service-Token": _WRITE_TOKEN})
        body = {
            "authContext": {
                "user_email": "alice@example.com",
                "access_level": "write",
                "allowed_agents": "all",
                "signature": "bad-signature",
                "nonce": "abc",
                "timestamp": 9999999999,
            }
        }
        with (
            patch("src.adk.auth_context.settings") as mock_settings,
            patch(
                "src.adk.auth_context.request_has_valid_internal_token",
                return_value=True,
            ),
        ):
            mock_settings.SLACK_AUTH_SECRET_KEY = "a" * 64
            mock_settings.okta_read_only_agents_list = _READ_ONLY_AGENTS

            with patch(
                "slack_app.auth_security.validate_auth_data",
                side_effect=Exception("bad sig"),
            ):
                _, level, _ = derive_auth_context_from_request(request, body)

        # HMAC branch fires → validation fails → deny (not falling to internal-token branch)
        assert level == "none"  # nosec
