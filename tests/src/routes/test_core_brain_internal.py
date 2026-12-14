"""Tests for the internal Core Brain Slack-archive sync hook."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from src.config.settings import settings
from src.routes.core_brain_internal import core_brain_slack_message_sync

_TOKEN = "test-internal-service-token"  # nosec B105


def _request(headers: dict[str, str]) -> MagicMock:
    req = MagicMock()
    req.headers = headers
    return req


@pytest.fixture
def listener() -> MagicMock:
    mock = MagicMock()
    mock.enabled = True
    with patch(
        "src.routes.core_brain_internal.get_core_brain_listener", return_value=mock
    ):
        yield mock


@pytest.mark.asyncio
async def test_rejects_request_without_token(
    monkeypatch: pytest.MonkeyPatch, listener: MagicMock
) -> None:
    monkeypatch.setattr(settings, "ADK_INTERNAL_SERVICE_TOKEN", _TOKEN)

    resp = await core_brain_slack_message_sync.__wrapped__(_request({}))

    assert resp.status_code == 403
    listener.notify_slack_channel_activity.assert_not_called()


@pytest.mark.asyncio
async def test_rejects_wrong_token(
    monkeypatch: pytest.MonkeyPatch, listener: MagicMock
) -> None:
    monkeypatch.setattr(settings, "ADK_INTERNAL_SERVICE_TOKEN", _TOKEN)

    resp = await core_brain_slack_message_sync.__wrapped__(
        _request({"X-Internal-Service-Token": "wrong"})
    )

    assert resp.status_code == 403
    listener.notify_slack_channel_activity.assert_not_called()


@pytest.mark.asyncio
async def test_rejects_when_server_token_unset(
    monkeypatch: pytest.MonkeyPatch, listener: MagicMock
) -> None:
    """An empty server token must never mean "no auth"."""
    monkeypatch.setattr(settings, "ADK_INTERNAL_SERVICE_TOKEN", "")

    resp = await core_brain_slack_message_sync.__wrapped__(
        _request({"X-Internal-Service-Token": ""})
    )

    assert resp.status_code == 403
    listener.notify_slack_channel_activity.assert_not_called()


@pytest.mark.asyncio
async def test_schedules_sync_with_valid_token(
    monkeypatch: pytest.MonkeyPatch, listener: MagicMock
) -> None:
    monkeypatch.setattr(settings, "ADK_INTERNAL_SERVICE_TOKEN", _TOKEN)

    resp = await core_brain_slack_message_sync.__wrapped__(
        _request({"X-Internal-Service-Token": _TOKEN})
    )

    assert resp.status_code == 200
    listener.notify_slack_channel_activity.assert_called_once()
