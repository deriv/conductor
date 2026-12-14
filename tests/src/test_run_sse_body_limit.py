"""Tests for the /run_sse request-body size limit (MED-4).

Regression: the limit used to be a hardcoded 1 MiB, so any Slack message
with a base64-inlined image attachment was rejected with HTTP 413 and the
user got the generic "my brain seems to be having issues" fallback. The
limit is now configurable via ``settings.ADK_RUN_SSE_MAX_BODY_BYTES`` and
defaults high enough for the Slack bot's worst-case multi-modal payload.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

import adk_server
from src.auth import INTERNAL_SERVICE_TOKEN_HEADER
from src.config.settings import settings

_TOKEN = "test-internal-sse-token"
_VALID_SESSION_ID = "1111111111.000001"


@pytest.fixture
def sse_client(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    """TestClient that can pass AuthorizationMiddleware via the internal token."""
    monkeypatch.setattr(settings, "ADK_INTERNAL_SERVICE_TOKEN", _TOKEN)
    yield TestClient(adk_server.app)


def test_oversized_body_is_rejected_with_413(
    sse_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Bodies over ADK_RUN_SSE_MAX_BODY_BYTES must be rejected pre-parse."""
    monkeypatch.setattr(settings, "ADK_RUN_SSE_MAX_BODY_BYTES", 1024)
    response = sse_client.post(
        "/run_sse",
        json={
            "sessionId": _VALID_SESSION_ID,
            "userId": "u1",
            "newMessage": {"role": "user", "parts": [{"text": "x" * 4096}]},
        },
        headers={INTERNAL_SERVICE_TOKEN_HEADER: _TOKEN},
    )
    assert response.status_code == 413
    assert response.json()["error"] == "Request payload too large"


def test_body_under_the_limit_passes_the_size_gate(
    sse_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A small body must get past the size check (fails later on auth here)."""
    monkeypatch.setattr(settings, "ADK_RUN_SSE_MAX_BODY_BYTES", 1024 * 1024)
    response = sse_client.post(
        "/run_sse",
        json={
            "sessionId": _VALID_SESSION_ID,
            "userId": "u1",
            "newMessage": {"role": "user", "parts": [{"text": "hello"}]},
        },
        headers={INTERNAL_SERVICE_TOKEN_HEADER: _TOKEN},
    )
    assert response.status_code != 413


def test_default_limit_fits_worst_case_slack_image_payload() -> None:
    """The default limit must fit SLACK_IMAGE_MAX_COUNT compressed images.

    Worst case: every image sits exactly at the compression target, base64
    inflates by 4/3, plus text/session JSON overhead. If this fails, image
    attachments will start 413-ing again.
    """
    worst_case = (
        settings.SLACK_IMAGE_MAX_COUNT
        * settings.SLACK_IMAGE_COMPRESS_TARGET_BYTES
        * 4
        // 3
    ) + 200_000  # generous text/JSON overhead
    assert settings.ADK_RUN_SSE_MAX_BODY_BYTES >= worst_case
