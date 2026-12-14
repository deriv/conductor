"""Shared fixtures for Slack app tests."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from src.config.settings import settings

_TEST_EMAIL = "tester@example.com"


@pytest.fixture
def allow_all_authorization(monkeypatch: pytest.MonkeyPatch):
    """Return a helper that makes a handler authorize every Slack user.

    The handler refuses all user requests when no authorization service is
    configured, so tests that exercise the request flow attach an approving
    stub here instead of relying on an open-by-default path.
    """
    monkeypatch.setattr(settings, "SLACK_AUTH_SECRET_KEY", "test-signing-key")

    def _apply(handler) -> None:
        handler.authorization_service = MagicMock()
        handler._get_user_email = MagicMock(return_value=_TEST_EMAIL)
        handler._check_authorization_with_timeout = MagicMock(
            return_value=(
                True,
                "Full access granted",
                {
                    "user_email": _TEST_EMAIL,
                    "access_level": "write",
                    "allowed_agents": "all",
                },
            )
        )

    return _apply
