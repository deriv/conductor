"""Unit tests for session log context helpers."""

from __future__ import annotations

import json
import logging

import pytest
import structlog
import structlog.contextvars

from src.logging.logger import configure_logging
from src.logging.request_context import (
    bind_log_context,
    clear_log_context,
    ensure_log_context,
)


@pytest.fixture(autouse=True)
def _clean_log_context() -> None:
    clear_log_context()
    yield
    clear_log_context()


class TestBindAndClear:
    def test_bind_sets_allowlisted_fields(self) -> None:
        bind_log_context(
            session_id="s1",
            user_id="u1",
            app_name="slack_orchestrator",
            channel_id="C123",
            slack_user_id="U456",
            secret="nope",
            token="also-nope",
        )
        ctx = structlog.contextvars.get_contextvars()
        assert ctx["session_id"] == "s1"  # nosec
        assert ctx["user_id"] == "u1"  # nosec
        assert ctx["app_name"] == "slack_orchestrator"  # nosec
        assert ctx["channel_id"] == "C123"  # nosec
        assert ctx["slack_user_id"] == "U456"  # nosec
        assert "secret" not in ctx  # nosec
        assert "token" not in ctx  # nosec

    def test_bind_skips_empty_values(self) -> None:
        bind_log_context(session_id="s1", channel_id=None, slack_user_id="")
        ctx = structlog.contextvars.get_contextvars()
        assert ctx == {"session_id": "s1"}  # nosec

    def test_clear_removes_fields(self) -> None:
        bind_log_context(session_id="s1", user_id="u1")
        clear_log_context()
        assert structlog.contextvars.get_contextvars() == {}  # nosec


class TestEnsure:
    def test_rebinds_when_session_id_missing(self) -> None:
        ensure_log_context("restored-session", user_id="u1")
        ctx = structlog.contextvars.get_contextvars()
        assert ctx["session_id"] == "restored-session"  # nosec
        assert ctx["user_id"] == "u1"  # nosec

    def test_noop_when_session_id_already_bound(self) -> None:
        bind_log_context(session_id="original", user_id="u1", app_name="app")
        ensure_log_context("other-session", user_id="u2", app_name="other")
        ctx = structlog.contextvars.get_contextvars()
        assert ctx["session_id"] == "original"  # nosec
        assert ctx["user_id"] == "u1"  # nosec
        assert ctx["app_name"] == "app"  # nosec

    def test_ignores_empty_session_id(self) -> None:
        ensure_log_context("")
        assert structlog.contextvars.get_contextvars() == {}  # nosec


class TestMergeIntoLogOutput:
    def test_bound_session_id_appears_without_call_site_kwarg(self) -> None:
        configure_logging()
        bind_log_context(session_id="thread-ts-1", user_id="U1")

        records: list[str] = []

        class _Capture(logging.Handler):
            def emit(self, record: logging.LogRecord) -> None:
                records.append(record.getMessage())

        handler = _Capture()
        root = logging.getLogger()
        root.addHandler(handler)
        try:
            structlog.get_logger("test.session_log_context").info("smoke_event")
        finally:
            root.removeHandler(handler)

        assert records, "expected at least one log record"  # nosec
        payload = json.loads(records[-1])
        assert payload["event"] == "smoke_event"  # nosec
        assert payload["session_id"] == "thread-ts-1"  # nosec
        assert payload["user_id"] == "U1"  # nosec
