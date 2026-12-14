"""Tests for centralized Langfuse telemetry initialization."""

from __future__ import annotations

import threading
import time
from unittest.mock import MagicMock, patch

import pytest

import src.telemetry as telemetry


def _settings(**overrides: object) -> MagicMock:
    s = MagicMock()
    s.ENABLE_LANGFUSE = True
    s.ENVIRONMENT = "test"
    s.LANGFUSE_PUBLIC_KEY = None
    s.LANGFUSE_SECRET_KEY = None
    s.LANGFUSE_BASE_URL = "https://monitoring-dev.your-conductor.example.com"
    s.LANGFUSE_AUTH_CHECK_TIMEOUT_SECONDS = 5.0
    s.LANGFUSE_FLUSH_AT = 100
    s.LANGFUSE_FLUSH_INTERVAL_SECONDS = 5.0
    s.LANGFUSE_EXPORT_TIMEOUT_SECONDS = 10
    s.LANGFUSE_HIDE_INPUT_MESSAGES = False
    s.LANGFUSE_HIDE_OUTPUT_MESSAGES = False
    s.LANGFUSE_TRACE_LITELLM_CALLS = True
    s.LANGFUSE_SHUTDOWN_FLUSH_TIMEOUT_SECONDS = 5.0
    for key, value in overrides.items():
        setattr(s, key, value)
    return s


@pytest.fixture(autouse=True)
def _reset_initialized():
    telemetry._initialized = False
    telemetry._telemetry_active = False
    with patch.object(telemetry, "_register_shutdown_flush") as _reg:
        yield _reg
    telemetry._initialized = True
    telemetry._telemetry_active = False


def test_disabled_skips_client_creation() -> None:
    with (
        patch.object(telemetry, "settings", _settings(ENABLE_LANGFUSE=False)),
        patch.object(telemetry, "get_client") as get_client,
    ):
        telemetry.initialize_telemetry()
    get_client.assert_not_called()


def test_enabled_auth_ok_instruments_adk() -> None:
    client = MagicMock()
    client.auth_check.return_value = True
    with (
        patch.object(telemetry, "settings", _settings()),
        patch.object(telemetry, "get_client", return_value=client),
        patch.object(telemetry, "GoogleADKInstrumentor") as instrumentor,
    ):
        telemetry.initialize_telemetry()
    instrumentor.return_value.instrument.assert_called_once_with()


def test_auth_failure_skips_instrumentation() -> None:
    client = MagicMock()
    client.auth_check.return_value = False
    with (
        patch.object(telemetry, "settings", _settings()),
        patch.object(telemetry, "get_client", return_value=client),
        patch.object(telemetry, "GoogleADKInstrumentor") as instrumentor,
    ):
        telemetry.initialize_telemetry()
    instrumentor.return_value.instrument.assert_not_called()


def test_auth_check_timeout_skips_instrumentation_without_blocking() -> None:
    client = MagicMock()
    client.auth_check.side_effect = lambda: time.sleep(5)
    started = time.perf_counter()
    with (
        patch.object(
            telemetry, "settings", _settings(LANGFUSE_AUTH_CHECK_TIMEOUT_SECONDS=0.05)
        ),
        patch.object(telemetry, "get_client", return_value=client),
        patch.object(telemetry, "GoogleADKInstrumentor") as instrumentor,
    ):
        telemetry.initialize_telemetry()
    elapsed = time.perf_counter() - started
    instrumentor.return_value.instrument.assert_not_called()
    assert elapsed < 2, "auth check must be bounded by the configured timeout"


def test_auth_check_exception_disables_telemetry_without_raising() -> None:
    client = MagicMock()
    client.auth_check.side_effect = RuntimeError("connection refused")
    with (
        patch.object(telemetry, "settings", _settings()),
        patch.object(telemetry, "get_client", return_value=client),
        patch.object(telemetry, "GoogleADKInstrumentor") as instrumentor,
    ):
        telemetry.initialize_telemetry()
    instrumentor.return_value.instrument.assert_not_called()


def test_initialize_is_idempotent() -> None:
    with (
        patch.object(telemetry, "settings", _settings(ENABLE_LANGFUSE=False)),
        patch.object(telemetry, "get_client") as get_client,
    ):
        telemetry.initialize_telemetry()
        telemetry.initialize_telemetry()
    get_client.assert_not_called()


def test_export_env_defaults_applied(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LANGFUSE_FLUSH_AT", raising=False)
    monkeypatch.delenv("LANGFUSE_FLUSH_INTERVAL", raising=False)
    monkeypatch.delenv("LANGFUSE_TIMEOUT", raising=False)
    with patch.object(telemetry, "settings", _settings()):
        telemetry._apply_export_env_defaults()
    assert telemetry.os.environ["LANGFUSE_FLUSH_AT"] == "100"
    assert telemetry.os.environ["LANGFUSE_FLUSH_INTERVAL"] == "5.0"
    assert telemetry.os.environ["LANGFUSE_TIMEOUT"] == "10"


def test_export_env_defaults_never_override_explicit_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LANGFUSE_FLUSH_AT", "500")
    with patch.object(telemetry, "settings", _settings()):
        telemetry._apply_export_env_defaults()
    assert telemetry.os.environ["LANGFUSE_FLUSH_AT"] == "500"


def test_hide_input_messages_builds_trace_config() -> None:
    client = MagicMock()
    client.auth_check.return_value = True
    with (
        patch.object(
            telemetry, "settings", _settings(LANGFUSE_HIDE_INPUT_MESSAGES=True)
        ),
        patch.object(telemetry, "get_client", return_value=client),
        patch.object(telemetry, "GoogleADKInstrumentor") as instrumentor,
    ):
        telemetry.initialize_telemetry()
    config = instrumentor.return_value.instrument.call_args.kwargs["config"]
    assert config.hide_input_messages is True


def test_no_trace_config_when_hiding_disabled() -> None:
    with patch.object(telemetry, "settings", _settings()):
        assert telemetry._instrument_kwargs() == {}


def test_concurrent_initialize_runs_once() -> None:
    barrier = threading.Barrier(8)

    def _worker() -> None:
        barrier.wait(timeout=5)
        telemetry.initialize_telemetry()

    client = MagicMock()
    client.auth_check.return_value = True
    with (
        patch.object(telemetry, "settings", _settings()),
        patch.object(telemetry, "get_client", return_value=client) as get_client,
        patch.object(telemetry, "GoogleADKInstrumentor"),
    ):
        threads = [threading.Thread(target=_worker) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
    assert get_client.call_count == 1


def test_abandoned_auth_check_thread_is_logged() -> None:
    client = MagicMock()
    client.auth_check.side_effect = lambda: time.sleep(5)
    with (
        patch.object(
            telemetry, "settings", _settings(LANGFUSE_AUTH_CHECK_TIMEOUT_SECONDS=0.05)
        ),
        patch.object(telemetry, "get_client", return_value=client),
        patch.object(telemetry, "GoogleADKInstrumentor"),
        patch.object(telemetry, "logger") as log,
    ):
        telemetry.initialize_telemetry()
    events = [call.args[0] for call in log.warning.call_args_list]
    assert "langfuse_auth_check_abandoned_thread" in events
    assert "langfuse_auth_check_timed_out_telemetry_disabled" in events


def test_credentials_mirrored_to_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LANGFUSE_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_SECRET_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_BASE_URL", raising=False)
    with patch.object(
        telemetry,
        "settings",
        _settings(LANGFUSE_PUBLIC_KEY="pk-test", LANGFUSE_SECRET_KEY="sk-test"),
    ):
        telemetry._mirror_credentials_to_env()
    assert telemetry.os.environ["LANGFUSE_PUBLIC_KEY"] == "pk-test"
    assert telemetry.os.environ["LANGFUSE_SECRET_KEY"] == "sk-test"
    assert (
        telemetry.os.environ["LANGFUSE_BASE_URL"]
        == "https://monitoring-dev.your-conductor.example.com"
    )


def test_credential_mirror_never_overrides_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-explicit")
    with patch.object(telemetry, "settings", _settings(LANGFUSE_PUBLIC_KEY="pk-x")):
        telemetry._mirror_credentials_to_env()
    assert telemetry.os.environ["LANGFUSE_PUBLIC_KEY"] == "pk-explicit"


def test_credential_mirror_skips_missing_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("LANGFUSE_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_SECRET_KEY", raising=False)
    with patch.object(telemetry, "settings", _settings()):
        telemetry._mirror_credentials_to_env()
    assert "LANGFUSE_PUBLIC_KEY" not in telemetry.os.environ
    assert "LANGFUSE_SECRET_KEY" not in telemetry.os.environ


def test_tracing_environment_mirrored(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LANGFUSE_TRACING_ENVIRONMENT", raising=False)
    with patch.object(telemetry, "settings", _settings(ENVIRONMENT="production")):
        telemetry._mirror_credentials_to_env()
    assert telemetry.os.environ["LANGFUSE_TRACING_ENVIRONMENT"] == "production"


def test_telemetry_active_flag_set_only_on_success() -> None:
    assert telemetry.telemetry_active() is False
    client = MagicMock()
    client.auth_check.return_value = True
    with (
        patch.object(telemetry, "settings", _settings()),
        patch.object(telemetry, "get_client", return_value=client),
        patch.object(telemetry, "GoogleADKInstrumentor"),
    ):
        telemetry.initialize_telemetry()
    assert telemetry.telemetry_active() is True


def test_telemetry_active_stays_false_on_auth_failure() -> None:
    client = MagicMock()
    client.auth_check.return_value = False
    with (
        patch.object(telemetry, "settings", _settings()),
        patch.object(telemetry, "get_client", return_value=client),
        patch.object(telemetry, "GoogleADKInstrumentor"),
    ):
        telemetry.initialize_telemetry()
    assert telemetry.telemetry_active() is False


def test_shutdown_flush_hook_registered_on_success(_reset_initialized) -> None:
    client = MagicMock()
    client.auth_check.return_value = True
    with (
        patch.object(telemetry, "settings", _settings()),
        patch.object(telemetry, "get_client", return_value=client),
        patch.object(telemetry, "GoogleADKInstrumentor"),
    ):
        telemetry.initialize_telemetry()
    _reset_initialized.assert_called_once()


def test_flush_with_timeout_completes() -> None:
    client = MagicMock()
    with (
        patch.object(
            telemetry, "settings", _settings(LANGFUSE_SHUTDOWN_FLUSH_TIMEOUT_SECONDS=2)
        ),
        patch.object(telemetry, "get_client", return_value=client),
        patch.object(telemetry, "logger") as log,
    ):
        telemetry._flush_with_timeout()
    client.flush.assert_called_once()
    assert log.info.call_args.args[0] == "langfuse_shutdown_flush_completed"


def test_flush_with_timeout_bounds_hung_flush() -> None:
    client = MagicMock()
    client.flush.side_effect = lambda: time.sleep(5)
    started = time.perf_counter()
    with (
        patch.object(
            telemetry,
            "settings",
            _settings(LANGFUSE_SHUTDOWN_FLUSH_TIMEOUT_SECONDS=0.05),
        ),
        patch.object(telemetry, "get_client", return_value=client),
        patch.object(telemetry, "logger") as log,
    ):
        telemetry._flush_with_timeout()
    assert time.perf_counter() - started < 2
    assert log.warning.call_args.args[0] == "langfuse_shutdown_flush_timed_out"


def test_flush_skipped_when_disabled() -> None:
    with (
        patch.object(
            telemetry, "settings", _settings(LANGFUSE_SHUTDOWN_FLUSH_TIMEOUT_SECONDS=0)
        ),
        patch.object(telemetry, "get_client") as get_client,
    ):
        telemetry._flush_with_timeout()
    get_client.assert_not_called()
