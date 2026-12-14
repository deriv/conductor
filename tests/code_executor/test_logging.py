"""Tests for code-executor structured logging."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from code_executor import logging_setup, main

# The executor fails closed on an unset secret (security review 2026-11-19), so
# these tests configure a real one and authenticate like any other caller.
_TEST_SECRET = "test-executor-secret"  # nosec B105 - test fixture, not a credential


@pytest.fixture(autouse=True)
def _reset_logging_config():
    """Allow configure_logging to re-run between tests."""
    logging_setup._configured = False
    yield
    logging_setup._configured = False


def test_json_formatter_includes_service_and_extras() -> None:
    formatter = logging_setup.JsonFormatter()
    record = logging.LogRecord(
        name="code_executor",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="execute_finished",
        args=(),
        exc_info=None,
    )
    record.session_name = "sess-1"
    record.exit_code = 0
    payload = json.loads(formatter.format(record))
    assert payload["event"] == "execute_finished"  # nosec
    assert payload["service"] == "code-executor"  # nosec
    assert payload["session_name"] == "sess-1"  # nosec
    assert payload["exit_code"] == 0  # nosec
    assert payload["level"] == "info"  # nosec


def test_execute_emits_structured_finish_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(main, "_WORKSPACE_PATH", str(tmp_path))
    monkeypatch.setattr(main, "_SECRET", _TEST_SECRET)
    client = TestClient(main.app, headers={"X-Executor-Secret": _TEST_SECRET})

    with caplog.at_level(logging.INFO, logger="code_executor"):
        response = client.post(
            "/execute",
            json={
                "session_name": "log-sess",
                "command": ["echo", "hello"],
                "timeout": 10,
            },
        )

    assert response.status_code == 200  # nosec
    assert response.json()["exit_code"] == 0  # nosec
    finish = [r for r in caplog.records if r.getMessage() == "execute_finished"]
    assert finish, "expected execute_finished log"  # nosec
    assert finish[0].session_name == "log-sess"  # nosec
    assert finish[0].command == "echo"  # nosec
    assert finish[0].exit_code == 0  # nosec


def test_auth_rejection_is_logged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(main, "_WORKSPACE_PATH", str(tmp_path))
    monkeypatch.setattr(main, "_SECRET", "expected-secret")
    client = TestClient(main.app, headers={"X-Executor-Secret": _TEST_SECRET})

    with caplog.at_level(logging.WARNING, logger="code_executor"):
        response = client.post(
            "/execute",
            json={"session_name": "s", "command": ["true"]},
            headers={"X-Executor-Secret": "wrong"},
        )

    assert response.status_code == 403  # nosec
    assert any(r.getMessage() == "auth_rejected" for r in caplog.records)  # nosec


def test_http_request_middleware_skips_health(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(main, "_WORKSPACE_PATH", str(tmp_path))
    monkeypatch.setattr(main, "_SECRET", _TEST_SECRET)
    client = TestClient(main.app, headers={"X-Executor-Secret": _TEST_SECRET})

    with caplog.at_level(logging.INFO, logger="code_executor"):
        assert client.get("/health").status_code == 200  # nosec
        assert (
            client.post(  # nosec
                "/execute",
                json={"session_name": "s", "command": ["true"], "timeout": 5},
            ).status_code
            == 200
        )

    http_logs = [r for r in caplog.records if r.getMessage() == "http_request"]
    assert http_logs  # nosec
    assert all(getattr(r, "path", None) != "/health" for r in http_logs)  # nosec
    assert any(getattr(r, "path", None) == "/execute" for r in http_logs)  # nosec
