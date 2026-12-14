"""Regression: sync Supabase I/O must not block the asyncio event loop."""

from __future__ import annotations

import asyncio
import time
from unittest.mock import patch

import httpx
import pytest
from postgrest.exceptions import APIError as PostgRESTAPIError

from src.supabase.retry import _execute_with_retry, run_sync_supabase


@pytest.mark.asyncio
async def test_run_sync_supabase_does_not_block_event_loop() -> None:
    """A slow PostgREST call must leave the loop free for other coroutines."""
    sleep_completed = False

    async def _quick() -> None:
        nonlocal sleep_completed
        await asyncio.sleep(0.05)
        sleep_completed = True

    def _slow() -> str:
        time.sleep(0.2)
        return "ok"

    quick_task = asyncio.create_task(_quick())
    result = await run_sync_supabase(_slow)
    await quick_task

    assert result == "ok"  # nosec B101
    assert sleep_completed, "event loop was blocked by sync Supabase I/O"  # nosec B101


@pytest.mark.asyncio
async def test_run_sync_supabase_stays_responsive_with_15_concurrent_calls() -> None:
    """Regression for the Slack 15-thread burst: DB I/O must not freeze uvicorn.

    Inline execution would serialize the heartbeat behind all 15 blocking calls
    (~750 ms here). Offloading lets the 50 ms heartbeat finish promptly. The
    dedicated supabase thread pool runs the calls concurrently.
    """
    heartbeat = asyncio.create_task(asyncio.sleep(0.05))

    def _slow(index: int) -> int:
        time.sleep(0.05)
        return index

    workers = [
        asyncio.create_task(run_sync_supabase(lambda index=index: _slow(index)))
        for index in range(15)
    ]

    await asyncio.wait_for(heartbeat, timeout=0.4)
    results = await asyncio.gather(*workers)
    assert results == list(range(15))  # nosec B101


@pytest.mark.asyncio
async def test_execute_with_retry_offloads_and_retries_timeout() -> None:
    """Timeouts retry after offload; a concurrent sleep still completes."""
    calls = {"n": 0}
    sleep_completed = False

    async def _quick() -> None:
        nonlocal sleep_completed
        await asyncio.sleep(0.05)
        sleep_completed = True

    def _flaky() -> str:
        calls["n"] += 1
        if calls["n"] < 2:
            time.sleep(0.1)
            raise httpx.ReadTimeout("timed out")
        return "ok"

    with patch("src.supabase.retry.settings") as mock_settings:
        mock_settings.SUPABASE_MAX_RETRIES = 2
        mock_settings.SUPABASE_BACKOFF_BASE = 0.01
        quick_task = asyncio.create_task(_quick())
        result = await _execute_with_retry(_flaky, context="test")
        await quick_task

    assert result == "ok"  # nosec B101
    assert calls["n"] == 2  # nosec B101
    assert sleep_completed, "event loop was blocked during retries"  # nosec B101


@pytest.mark.asyncio
async def test_execute_with_retry_raises_4xx_immediately() -> None:
    def _client_error() -> None:
        raise PostgRESTAPIError(
            {"message": "nope", "code": "42501", "hint": None, "details": None}
        )

    with patch("src.supabase.retry.settings") as mock_settings:
        mock_settings.SUPABASE_MAX_RETRIES = 3
        mock_settings.SUPABASE_BACKOFF_BASE = 0.01
        with pytest.raises(PostgRESTAPIError):
            await _execute_with_retry(_client_error)


@pytest.mark.asyncio
async def test_execute_with_retry_raises_unique_violation_immediately() -> None:
    calls = {"n": 0}

    def _unique() -> None:
        calls["n"] += 1
        raise PostgRESTAPIError(
            {
                "message": 'duplicate key value violates unique constraint "storage_sessions_pkey"',
                "code": "23505",
                "hint": None,
                "details": "Key (app_name, user_email, id)=(slack_orchestrator, thread-x, 1) already exists.",
            }
        )

    with patch("src.supabase.retry.settings") as mock_settings:
        mock_settings.SUPABASE_MAX_RETRIES = 3
        mock_settings.SUPABASE_BACKOFF_BASE = 0.01
        with pytest.raises(PostgRESTAPIError) as exc_info:
            await _execute_with_retry(_unique)

    assert exc_info.value.code == "23505"  # nosec B101
    assert calls["n"] == 1  # nosec B101
