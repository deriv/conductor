"""Tests for the browser profile cleanup after-agent callback."""

from __future__ import annotations

from unittest.mock import MagicMock

import httpx
import pytest

import discovery_agent.callbacks.browser_session_cleanup as browser_session_cleanup


def _http_status_error(status_code: int) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "http://openclaw-browser:18788/stop")
    response = httpx.Response(status_code, request=request)
    return httpx.HTTPStatusError(
        f"{status_code} error", request=request, response=response
    )


@pytest.mark.asyncio
async def test_teardown_stop_404_logs_debug_not_warning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A 404 from /stop means there was nothing to clean up — not a failure."""
    client = MagicMock()
    client.stop = MagicMock(side_effect=_http_status_error(404))
    client.close = MagicMock()
    monkeypatch.setattr(
        browser_session_cleanup, "BrowserClient", MagicMock(return_value=client)
    )
    monkeypatch.setattr(
        browser_session_cleanup,
        "get_snapshot_store",
        MagicMock(return_value=MagicMock(clear_session=MagicMock())),
    )
    monkeypatch.setattr(browser_session_cleanup, "clear_known_nav_targets", MagicMock())
    logger = MagicMock()
    monkeypatch.setattr(browser_session_cleanup, "logger", logger)

    browser_session_cleanup._teardown(profile="session_abc123", invocation_id="inv-1")

    client.stop.assert_called_once_with("session_abc123")
    client.close.assert_called_once()
    logger.debug.assert_called_once()
    assert logger.debug.call_args.args[0] == "browser_profile_stop_noop_not_found"
    logger.warning.assert_not_called()


@pytest.mark.asyncio
async def test_teardown_stop_other_http_error_logs_warning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A non-404 HTTP failure is still surfaced at warning level."""
    client = MagicMock()
    client.stop = MagicMock(side_effect=_http_status_error(500))
    client.close = MagicMock()
    monkeypatch.setattr(
        browser_session_cleanup, "BrowserClient", MagicMock(return_value=client)
    )
    monkeypatch.setattr(
        browser_session_cleanup,
        "get_snapshot_store",
        MagicMock(return_value=MagicMock(clear_session=MagicMock())),
    )
    monkeypatch.setattr(browser_session_cleanup, "clear_known_nav_targets", MagicMock())
    logger = MagicMock()
    monkeypatch.setattr(browser_session_cleanup, "logger", logger)

    browser_session_cleanup._teardown(profile="session_abc123", invocation_id="inv-1")

    logger.warning.assert_called_once()
    assert logger.warning.call_args.args[0] == "browser_profile_stop_failed"
    logger.debug.assert_not_called()


@pytest.mark.asyncio
async def test_teardown_stop_success_logs_info(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A successful stop is logged at info level, no warning/debug noise."""
    client = MagicMock()
    client.stop = MagicMock(return_value={"status": "ok"})
    client.close = MagicMock()
    monkeypatch.setattr(
        browser_session_cleanup, "BrowserClient", MagicMock(return_value=client)
    )
    monkeypatch.setattr(
        browser_session_cleanup,
        "get_snapshot_store",
        MagicMock(return_value=MagicMock(clear_session=MagicMock())),
    )
    monkeypatch.setattr(browser_session_cleanup, "clear_known_nav_targets", MagicMock())
    logger = MagicMock()
    monkeypatch.setattr(browser_session_cleanup, "logger", logger)

    browser_session_cleanup._teardown(profile="session_abc123", invocation_id="inv-1")

    logger.info.assert_any_call(
        "browser_profile_stopped", profile="session_abc123", invocation_id="inv-1"
    )
    logger.warning.assert_not_called()
    logger.debug.assert_not_called()


@pytest.mark.asyncio
async def test_cleanup_browser_session_awaits_teardown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cleanup must finish teardown before returning — not create_task fire-and-forget."""
    teardown = MagicMock()
    monkeypatch.setattr(browser_session_cleanup, "_teardown", teardown)
    monkeypatch.setattr(
        browser_session_cleanup, "_derive_session_profile", lambda _id: "session_abc123"
    )
    ctx = MagicMock()
    ctx.invocation_id = "inv-1"

    result = await browser_session_cleanup.cleanup_browser_session(ctx)

    assert result is None
    teardown.assert_called_once_with(profile="session_abc123", invocation_id="inv-1")
