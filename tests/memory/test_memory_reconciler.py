"""Unit tests for MemoryReconciler."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.memory.reconciler import MemoryReconciler


def _make_reconciler(rpc_rows: list[dict]) -> tuple[MemoryReconciler, MagicMock]:
    memory_service = MagicMock()
    rpc_builder = MagicMock()
    rpc_builder.execute = MagicMock(return_value=MagicMock(data=rpc_rows))
    memory_service.supabase_client.rpc = MagicMock(return_value=rpc_builder)
    memory_service.add_session_to_memory = AsyncMock()
    return MemoryReconciler(memory_service), memory_service


@pytest.mark.asyncio
async def test_reconcile_once_reindexes_unindexed_sessions() -> None:
    rows = [
        {
            "app_name": "slack_orchestrator",
            "user_email": "user@example.com",
            "session_id": "session-1",
        },
        {
            "app_name": "discovery_agent",
            "user_email": "other@example.com",
            "session_id": "session-2",
        },
    ]
    reconciler, memory_service = _make_reconciler(rows)

    count = await reconciler.reconcile_once()

    assert count == 2  # nosec
    assert memory_service.add_session_to_memory.await_count == 2  # nosec
    sessions = [
        call.kwargs["session"]
        for call in memory_service.add_session_to_memory.await_args_list
    ]
    assert (sessions[0].app_name, sessions[0].user_id, sessions[0].id) == (  # nosec
        "slack_orchestrator",
        "user@example.com",
        "session-1",
    )
    assert (sessions[1].app_name, sessions[1].user_id, sessions[1].id) == (  # nosec
        "discovery_agent",
        "other@example.com",
        "session-2",
    )

    rpc_name = memory_service.supabase_client.rpc.call_args.args[0]
    rpc_params = memory_service.supabase_client.rpc.call_args.args[1]
    assert rpc_name == "unindexed_memory_sessions"  # nosec
    assert "since" in rpc_params and "max_sessions" in rpc_params  # nosec


@pytest.mark.asyncio
async def test_reconcile_once_noop_when_nothing_unindexed() -> None:
    reconciler, memory_service = _make_reconciler([])

    count = await reconciler.reconcile_once()

    assert count == 0  # nosec
    memory_service.add_session_to_memory.assert_not_awaited()  # nosec


@pytest.mark.asyncio
async def test_loop_swallows_sweep_errors_and_stops() -> None:
    reconciler, memory_service = _make_reconciler([])
    memory_service.supabase_client.rpc = MagicMock(
        side_effect=RuntimeError("supabase down")
    )

    reconciler.start()
    await asyncio.sleep(0)  # let one failing sweep run
    await asyncio.wait_for(reconciler.stop(), timeout=5.0)

    assert reconciler._task is None  # nosec  # noqa: SLF001
