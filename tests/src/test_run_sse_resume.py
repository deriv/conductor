"""Tests for /run_sse resumeSession vs a normal new user turn."""

from __future__ import annotations

from collections.abc import Iterator
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

import adk_server
from src.auth import INTERNAL_SERVICE_TOKEN_HEADER
from src.config.settings import settings
from src.shutdown import (
    GRACEFUL_SHUTDOWN_TIMEOUT_SECONDS,
    build_draining_uvicorn_config,
)

_TOKEN = "test-internal-sse-token"


@pytest.fixture
def sse_client(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    """TestClient that can pass AuthorizationMiddleware via the internal token."""
    monkeypatch.setattr(settings, "ADK_INTERNAL_SERVICE_TOKEN", _TOKEN)
    yield TestClient(adk_server.app)


def test_resume_does_not_pass_original_user_text_to_runner() -> None:
    """resumeSession must ignore client newMessage parts."""
    original = "please create the pull request now"
    content = adk_server._run_message_from_body(
        {
            "resumeSession": True,
            "newMessage": {"role": "user", "parts": [{"text": original}]},
        }
    )
    texts = [p.text for p in content.parts if getattr(p, "text", None)]
    assert original not in texts
    assert adk_server._RESUME_CONTINUE_TEXT in texts


def test_normal_run_uses_client_new_message() -> None:
    """Absent resumeSession, newMessage is a new user turn."""
    content = adk_server._run_message_from_body(
        {"newMessage": {"role": "user", "parts": [{"text": "hello world"}]}}
    )
    texts = [p.text for p in content.parts if getattr(p, "text", None)]
    assert texts == ["hello world"]
    assert adk_server._RESUME_CONTINUE_TEXT not in texts


def test_resume_session_false_is_a_normal_turn() -> None:
    """Only an explicit JSON true is a resume."""
    content = adk_server._run_message_from_body(
        {
            "resumeSession": False,
            "newMessage": {"role": "user", "parts": [{"text": "hello"}]},
        }
    )
    texts = [p.text for p in content.parts if getattr(p, "text", None)]
    assert texts == ["hello"]


def test_draining_uvicorn_config_sets_graceful_shutdown_timeout() -> None:
    """SIGTERM must close leftover SSE instead of waiting unbounded."""
    config = build_draining_uvicorn_config("adk_server:app", host="0.0.0.0", port=8000)
    assert config.timeout_graceful_shutdown == GRACEFUL_SHUTDOWN_TIMEOUT_SECONDS
    assert GRACEFUL_SHUTDOWN_TIMEOUT_SECONDS == 15.0


def test_resume_rejects_invalid_session_id(sse_client: TestClient) -> None:
    """Resume uses the same sessionId allowlist as a normal run."""
    response = sse_client.post(
        "/run_sse",
        json={
            "sessionId": "not a valid id!",
            "resumeSession": True,
            "userId": "u1",
        },
        headers={INTERNAL_SERVICE_TOKEN_HEADER: _TOKEN},
    )
    assert response.status_code == 400
    assert response.json()["error"] == "Invalid sessionId format"


def test_resume_rejects_access_level_none(sse_client: TestClient) -> None:
    """Resume must not start an unauthenticated agent run."""
    with patch(
        "adk_server.derive_auth_context_from_request",
        return_value=("unknown", "none", []),
    ):
        response = sse_client.post(
            "/run_sse",
            json={
                "sessionId": "1111111111.000001",
                "resumeSession": True,
                "userId": "u1",
                "newMessage": {"role": "user", "parts": [{"text": "replay me"}]},
            },
            headers={INTERNAL_SERVICE_TOKEN_HEADER: _TOKEN},
        )
    assert response.status_code == 403
    assert response.json()["error"] == "Forbidden"


def test_usable_resume_session_requires_events() -> None:
    assert adk_server._usable_resume_session(None) is False
    assert adk_server._usable_resume_session(MagicMock(events=[])) is False
    assert adk_server._usable_resume_session(MagicMock(events=[object()])) is True


def _authorized_resume_post(sse_client: TestClient, session_svc: MagicMock):
    with (
        patch(
            "adk_server.derive_auth_context_from_request",
            return_value=("u@x", "write", "all"),
        ),
        patch("adk_server.get_session_service", return_value=session_svc),
        patch("adk_server.Runner") as runner_cls,
    ):
        response = sse_client.post(
            "/run_sse",
            json={
                "sessionId": "1111111111.000001",
                "resumeSession": True,
                "userId": "thread-C1",
                "authContext": {
                    "access_level": "write",
                    "user_email": "u@x",
                    "allowed_agents": "all",
                },
            },
            headers={INTERNAL_SERVICE_TOKEN_HEADER: _TOKEN},
        )
    return response, runner_cls


def test_resume_rejects_missing_session(sse_client: TestClient) -> None:
    session_svc = MagicMock()
    session_svc.get_session = AsyncMock(return_value=None)
    response, runner_cls = _authorized_resume_post(sse_client, session_svc)
    assert response.status_code == 404
    assert response.json()["error"] == "Session not found"
    runner_cls.assert_not_called()
    session_svc.get_session.assert_awaited_once()


def test_resume_rejects_empty_session(sse_client: TestClient) -> None:
    session_svc = MagicMock()
    session_svc.get_session = AsyncMock(return_value=MagicMock(events=[]))
    response, runner_cls = _authorized_resume_post(sse_client, session_svc)
    assert response.status_code == 404
    assert response.json()["error"] == "Session not found"
    runner_cls.assert_not_called()
