"""Unit tests for SupabaseMemoryService."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.memory.supabase import SupabaseMemoryService, _fingerprint_index


def _message_row(
    message_id: str,
    *,
    text: str | None = "hello world",
    author: str = "user",
) -> dict:
    if text is None:
        message_data = {"author": author}
    else:
        message_data = {
            "author": author,
            "content": {"role": "user", "parts": [{"text": text}]},
            "timestamp": 1_700_000_000.0,
        }
    return {
        "id": message_id,
        "message_data": message_data,
        "timestamp": "2024-01-01T00:00:00+00:00",
    }


@pytest.fixture
def memory_service() -> SupabaseMemoryService:
    service = SupabaseMemoryService(
        supabase_url="https://test.supabase.co",
        supabase_api_key="test-key",
    )
    service.supabase_client = MagicMock()
    return service


@pytest.fixture
def session() -> SimpleNamespace:
    return SimpleNamespace(
        app_name="slack_orchestrator",
        user_id="user@example.com",
        id="session-1",
    )


def _build_incremental_client(
    select_data: list[dict],
    existing_memories: list[dict] | None = None,
) -> MagicMock:
    client = MagicMock()
    select_builder = MagicMock()
    select_builder.eq = MagicMock(return_value=select_builder)
    select_builder.in_ = MagicMock(return_value=select_builder)
    select_builder.execute = MagicMock(return_value=MagicMock(data=select_data))

    delete_builder = MagicMock()
    delete_builder.in_ = MagicMock(return_value=delete_builder)
    delete_builder.execute = MagicMock(return_value=MagicMock())

    insert_builder = MagicMock()
    insert_builder.execute = MagicMock(return_value=MagicMock())

    update_builder = MagicMock()
    update_builder.eq = MagicMock(return_value=update_builder)
    update_builder.execute = MagicMock(return_value=MagicMock())

    memories_select_builder = MagicMock()
    memories_select_builder.in_ = MagicMock(return_value=memories_select_builder)
    memories_select_builder.execute = MagicMock(
        return_value=MagicMock(data=existing_memories or [])
    )

    messages_table = MagicMock()
    messages_table.select = MagicMock(return_value=select_builder)

    memories_table = MagicMock()
    memories_table.delete = MagicMock(return_value=delete_builder)
    memories_table.insert = MagicMock(return_value=insert_builder)
    memories_table.update = MagicMock(return_value=update_builder)
    memories_table.select = MagicMock(return_value=memories_select_builder)

    def table(name: str) -> MagicMock:
        if name == "storage_messages":
            return messages_table
        if name == "storage_memories":
            return memories_table
        raise AssertionError(name)

    client.table = MagicMock(side_effect=table)
    return client


@pytest.mark.asyncio
async def test_add_session_to_memory_indexes_only_content_parts(
    memory_service: SupabaseMemoryService,
    session: SimpleNamespace,
) -> None:
    client = _build_incremental_client(
        [
            _message_row("msg-1", text="remember this"),
            _message_row("msg-2", text=None),
        ]
    )
    memory_service.supabase_client = client
    with (
        patch(
            "src.memory.supabase._execute_with_retry",
            new=AsyncMock(side_effect=lambda call, ctx="": call()),
        ),
        patch.object(
            memory_service, "_flush_embeddings", new=AsyncMock()
        ) as flush_mock,
    ):
        await memory_service.add_session_to_memory(session)

    memories_table = client.table("storage_memories")
    memories_table.insert.assert_called_once_with(
        [{"message_id": "msg-1", "search_text": "remember this"}]
    )
    flush_mock.assert_awaited_once_with(["msg-1"])


@pytest.mark.asyncio
async def test_add_session_to_memory_reingest_skips_unchanged(
    memory_service: SupabaseMemoryService,
    session: SimpleNamespace,
) -> None:
    rows = [_message_row("msg-1"), _message_row("msg-2")]
    client = _build_incremental_client(
        rows,
        existing_memories=[
            {"message_id": "msg-1", "search_text": "hello world"},
            {"message_id": "msg-2", "search_text": "hello world"},
        ],
    )
    memory_service.supabase_client = client
    with (
        patch(
            "src.memory.supabase._execute_with_retry",
            new=AsyncMock(side_effect=lambda call, ctx="": call()),
        ),
        patch.object(
            memory_service, "_flush_embeddings", new=AsyncMock()
        ) as flush_mock,
    ):
        await memory_service.add_session_to_memory(session)
        await memory_service.add_session_to_memory(session)

    memories_table = client.table("storage_memories")
    memories_table.insert.assert_not_called()
    memories_table.update.assert_not_called()
    flush_mock.assert_not_awaited()


@pytest.mark.asyncio
async def test_add_session_to_memory_updates_changed_search_text(
    memory_service: SupabaseMemoryService,
    session: SimpleNamespace,
) -> None:
    client = _build_incremental_client(
        [_message_row("msg-1", text="updated text")],
        existing_memories=[{"message_id": "msg-1", "search_text": "old text"}],
    )
    memory_service.supabase_client = client
    with (
        patch(
            "src.memory.supabase._execute_with_retry",
            new=AsyncMock(side_effect=lambda call, ctx="": call()),
        ),
        patch.object(
            memory_service, "_flush_embeddings", new=AsyncMock()
        ) as flush_mock,
    ):
        await memory_service.add_session_to_memory(session)

    memories_table = client.table("storage_memories")
    memories_table.update.assert_called_once()
    update_builder = memories_table.update.return_value
    update_builder.eq.assert_called_once_with("message_id", "msg-1")
    flush_mock.assert_awaited_once_with(["msg-1"])


@pytest.mark.asyncio
async def test_add_session_to_memory_serializes_concurrent_saves_for_same_session(
    memory_service: SupabaseMemoryService,
    session: SimpleNamespace,
) -> None:
    """Concurrent saves for one session must not overlap (per-session asyncio.Lock)."""
    rows = [_message_row("msg-1")]
    client = _build_incremental_client(rows)
    memory_service.supabase_client = client

    active = 0
    max_active = 0
    metrics_lock = asyncio.Lock()

    async def slow_load(_session: SimpleNamespace) -> list[dict]:
        nonlocal active, max_active
        async with metrics_lock:
            active += 1
            max_active = max(max_active, active)
        await asyncio.sleep(0.05)
        async with metrics_lock:
            active -= 1
        return rows

    with (
        patch.object(
            memory_service, "_load_session_rows", new=AsyncMock(side_effect=slow_load)
        ),
        patch(
            "src.memory.supabase._execute_with_retry",
            new=AsyncMock(side_effect=lambda call, ctx="": call()),
        ),
        patch.object(memory_service, "_flush_embeddings", new=AsyncMock()),
    ):
        await asyncio.gather(
            memory_service.add_session_to_memory(session),
            memory_service.add_session_to_memory(session),
        )

    assert max_active == 1  # nosec


@pytest.mark.asyncio
async def test_fingerprint_dedup_skips_second_save(
    memory_service: SupabaseMemoryService,
    session: SimpleNamespace,
) -> None:
    rows = [_message_row("msg-1")]
    client = _build_incremental_client(rows)
    memory_service.supabase_client = client
    key = memory_service._session_key(session)  # noqa: SLF001
    target = {"msg-1": "hello world"}
    memory_service._last_saved_fingerprint[key] = _fingerprint_index(target)  # noqa: SLF001

    with patch(
        "src.memory.supabase._execute_with_retry",
        new=AsyncMock(side_effect=lambda call, ctx="": call()),
    ):
        await memory_service.add_session_to_memory(session)

    client.table("storage_memories").insert.assert_not_called()


@pytest.mark.asyncio
async def test_flush_embeddings_writes_vectors(
    memory_service: SupabaseMemoryService,
) -> None:
    fetch_builder = MagicMock()
    fetch_builder.in_ = MagicMock(return_value=fetch_builder)
    fetch_builder.is_ = MagicMock(return_value=fetch_builder)
    fetch_builder.execute = MagicMock(
        return_value=MagicMock(
            data=[
                {"message_id": "msg-1", "search_text": "deploy staging"},
                {"message_id": "msg-2", "search_text": "  "},
            ]
        )
    )

    update_builder = MagicMock()
    update_builder.eq = MagicMock(return_value=update_builder)
    update_builder.execute = MagicMock(return_value=MagicMock())

    memories_table = MagicMock()
    memories_table.select = MagicMock(return_value=fetch_builder)
    memories_table.update = MagicMock(return_value=update_builder)

    client = MagicMock()
    client.table = MagicMock(return_value=memories_table)
    memory_service.supabase_client = client

    embed_mock = AsyncMock(return_value=[[0.1, 0.2]])
    retry_mock = AsyncMock(side_effect=lambda call, ctx="": call())

    with (
        patch("src.memory.supabase._execute_with_retry", new=retry_mock),
        patch("src.memory.supabase.embed_texts", new=embed_mock),
        patch("src.memory.supabase.cast_to_pgvector", return_value="[0.1,0.2]"),
        patch("src.memory.supabase.settings.ADK_MEMORY_EMBEDDING_ENABLED", True),
        patch("src.memory.supabase.settings.ADK_MEMORY_EMBEDDING_BATCH_SIZE", 50),
    ):
        await memory_service._flush_embeddings(["msg-1", "msg-2"])

    embed_mock.assert_awaited_once_with(["deploy staging"])
    memories_table.update.assert_called_once_with({"embedding": "[0.1,0.2]"})
    update_builder.eq.assert_called_once_with("message_id", "msg-1")
    update_retry_calls = [
        call.kwargs.get("ctx", call.args[1] if len(call.args) > 1 else "")
        for call in retry_mock.await_args_list
    ]
    assert any(ctx.startswith("flush_embeddings:update:") for ctx in update_retry_calls)  # nosec


@pytest.mark.asyncio
async def test_search_memory_hybrid_rpc(memory_service: SupabaseMemoryService) -> None:
    rpc_res = MagicMock(
        data=[
            {
                "message_id": "msg-1",
                "message_data": {
                    "author": "user",
                    "content": {
                        "role": "user",
                        "parts": [{"text": "release to production"}],
                    },
                    "timestamp": 1_700_000_000.0,
                },
                "msg_timestamp": "2024-01-01T00:00:00+00:00",
                "hybrid_score": 0.85,
            }
        ]
    )
    rpc_builder = MagicMock()
    rpc_builder.execute = MagicMock(return_value=rpc_res)
    memory_service.supabase_client.rpc = MagicMock(return_value=rpc_builder)

    with (
        patch("src.memory.supabase.settings.ADK_MEMORY_EMBEDDING_ENABLED", True),
        patch(
            "src.memory.supabase.embed_query",
            new=AsyncMock(return_value=[0.5, 0.6]),
        ),
        patch(
            "src.memory.supabase._execute_with_retry",
            new=AsyncMock(side_effect=lambda call, ctx="": call()),
        ),
        patch.object(memory_service, "_search_fts", new=AsyncMock()) as fts_mock,
    ):
        response = await memory_service.search_memory(
            app_name="slack_orchestrator",
            user_id="user@example.com",
            query="what did we decide about deploy?",
        )

    fts_mock.assert_not_awaited()
    memory_service.supabase_client.rpc.assert_called_once()
    assert rpc_builder.execute.call_count == 1  # nosec
    rpc_args = memory_service.supabase_client.rpc.call_args
    assert rpc_args.args[0] == "hybrid_match_storage_memories"  # nosec
    assert len(response.memories) == 1  # nosec


@pytest.mark.asyncio
async def test_search_memory_fts_fallback(
    memory_service: SupabaseMemoryService,
) -> None:
    rpc_res = MagicMock(
        data=[
            {
                "message_id": "msg-1",
                "message_data": {
                    "author": "user",
                    "content": {"role": "user", "parts": [{"text": "JIRA-123 fix"}]},
                    "timestamp": 1_700_000_000.0,
                },
                "msg_timestamp": "2024-01-01T00:00:00+00:00",
            }
        ]
    )
    rpc_builder = MagicMock()
    rpc_builder.execute = MagicMock(return_value=rpc_res)
    memory_service.supabase_client.rpc = MagicMock(return_value=rpc_builder)

    with (
        patch("src.memory.supabase.settings.ADK_MEMORY_EMBEDDING_ENABLED", False),
        patch(
            "src.memory.supabase._execute_with_retry",
            new=AsyncMock(side_effect=lambda call, ctx="": call()),
        ),
    ):
        response = await memory_service.search_memory(
            app_name="slack_orchestrator",
            user_id="user@example.com",
            query="JIRA-123",
        )

    rpc_args = memory_service.supabase_client.rpc.call_args
    assert rpc_args.args[0] == "fts_match_storage_memories"  # nosec
    assert len(response.memories) == 1  # nosec


@pytest.mark.asyncio
async def test_search_memory_hybrid_failure_falls_back_to_fts(
    memory_service: SupabaseMemoryService,
) -> None:
    fts_res = MagicMock(
        data=[
            {
                "message_id": "msg-1",
                "message_data": {
                    "author": "user",
                    "content": {"role": "user", "parts": [{"text": "deploy staging"}]},
                    "timestamp": 1_700_000_000.0,
                },
                "msg_timestamp": "2024-01-01T00:00:00+00:00",
            }
        ]
    )
    rpc_builder = MagicMock()
    rpc_builder.execute = MagicMock(return_value=fts_res)
    memory_service.supabase_client.rpc = MagicMock(return_value=rpc_builder)

    with (
        patch("src.memory.supabase.settings.ADK_MEMORY_EMBEDDING_ENABLED", True),
        patch.object(
            memory_service,
            "_search_hybrid",
            new=AsyncMock(side_effect=RuntimeError("hybrid down")),
        ) as hybrid_mock,
        patch(
            "src.memory.supabase._execute_with_retry",
            new=AsyncMock(side_effect=lambda call, ctx="": call()),
        ),
    ):
        response = await memory_service.search_memory(
            app_name="slack_orchestrator",
            user_id="user@example.com",
            query="staging",
        )

    hybrid_mock.assert_awaited_once_with(
        app_name="slack_orchestrator",
        user_id="user@example.com",
        query="staging",
    )
    assert len(response.memories) == 1  # nosec
    assert (
        memory_service.supabase_client.rpc.call_args.args[0]
        == "fts_match_storage_memories"
    )  # nosec


@pytest.mark.asyncio
async def test_search_memory_empty_query_returns_recent(
    memory_service: SupabaseMemoryService,
) -> None:
    recent_res = MagicMock(
        data=[
            {
                "message_data": {
                    "author": "user",
                    "content": {"role": "user", "parts": [{"text": "newest message"}]},
                    "timestamp": 1_700_000_200.0,
                },
                "timestamp": "2024-01-01T00:02:00+00:00",
            }
        ]
    )
    select_builder = MagicMock()
    select_builder.eq = MagicMock(return_value=select_builder)
    select_builder.order = MagicMock(return_value=select_builder)
    select_builder.limit = MagicMock(return_value=select_builder)
    select_builder.execute = MagicMock(return_value=recent_res)

    messages_table = MagicMock()
    messages_table.select = MagicMock(return_value=select_builder)
    memory_service.supabase_client.table = MagicMock(return_value=messages_table)

    with (
        patch("src.memory.supabase.settings.ADK_MEMORY_SEARCH_LIMIT", 5),
        patch(
            "src.memory.supabase._execute_with_retry",
            new=AsyncMock(side_effect=lambda call, ctx="": call()),
        ),
    ):
        response = await memory_service.search_memory(
            app_name="slack_orchestrator",
            user_id="user@example.com",
            query="   ",
        )

    select_builder.order.assert_called_once_with("timestamp", desc=True)
    assert len(response.memories) == 1  # nosec


@pytest.mark.asyncio
async def test_save_session_to_memory_callback_noops_without_service() -> None:
    from slack_orchestrator.callbacks.session_memory import (
        save_session_to_memory_callback,
    )

    callback_context = MagicMock()
    callback_context._invocation_context.memory_service = None

    result = save_session_to_memory_callback(callback_context)

    assert result is None  # nosec


@pytest.mark.asyncio
async def test_save_session_to_memory_callback_schedules_background_save() -> None:
    """The callback returns immediately; the save runs as a background task."""
    from slack_orchestrator.callbacks.session_memory import (
        drain_pending_saves,
        save_session_to_memory_callback,
    )

    callback_context = MagicMock()
    memory_service = MagicMock()
    memory_service.add_session_to_memory = AsyncMock()
    callback_context._invocation_context.memory_service = memory_service
    session = SimpleNamespace(
        app_name="slack_orchestrator",
        user_id="user@example.com",
        id="session-1",
    )
    callback_context._invocation_context.session = session

    result = save_session_to_memory_callback(callback_context)

    # Returns synchronously without awaiting the save.
    assert result is None  # nosec
    memory_service.add_session_to_memory.assert_not_called()  # nosec

    # The background task performs the save shortly after.
    await drain_pending_saves(timeout=5.0)
    memory_service.add_session_to_memory.assert_awaited_once_with(session=session)  # nosec


@pytest.mark.asyncio
async def test_save_session_to_memory_callback_does_not_block_on_slow_save() -> None:
    """A slow/hung save must not delay the after_agent callback returning."""
    from slack_orchestrator.callbacks.session_memory import (
        drain_pending_saves,
        save_session_to_memory_callback,
    )

    release = asyncio.Event()

    async def slow_save(**_kwargs: object) -> None:
        await release.wait()

    callback_context = MagicMock()
    memory_service = MagicMock()
    memory_service.add_session_to_memory = slow_save
    callback_context._invocation_context.memory_service = memory_service
    callback_context._invocation_context.session = SimpleNamespace(
        app_name="slack_orchestrator",
        user_id="user@example.com",
        id="session-slow",
    )

    save_session_to_memory_callback(callback_context)
    await asyncio.sleep(0)  # let the background task start and block on `release`

    release.set()
    await drain_pending_saves(timeout=5.0)


@pytest.mark.asyncio
async def test_await_pending_memory_save_waits_for_previous_turn() -> None:
    """The before-agent hook blocks until the prior turn's save has finished."""
    from slack_orchestrator.callbacks.session_memory import (
        await_pending_memory_save,
        save_session_to_memory_callback,
    )

    release = asyncio.Event()
    completed = False

    async def slow_save(**_kwargs: object) -> None:
        nonlocal completed
        await release.wait()
        completed = True

    session = SimpleNamespace(
        app_name="slack_orchestrator",
        user_id="user@example.com",
        id="session-ordering",
    )
    callback_context = MagicMock()
    callback_context._invocation_context.memory_service = MagicMock()
    callback_context._invocation_context.memory_service.add_session_to_memory = (
        slow_save
    )
    callback_context._invocation_context.session = session

    save_session_to_memory_callback(callback_context)
    await asyncio.sleep(0)

    waiter = asyncio.create_task(await_pending_memory_save(callback_context))
    await asyncio.sleep(0)
    assert not waiter.done()  # nosec — still blocked on the pending save

    release.set()
    await asyncio.wait_for(waiter, timeout=5.0)
    assert completed  # nosec

    # Once drained, a subsequent before-agent wait is a no-op.
    await await_pending_memory_save(callback_context)


@pytest.mark.asyncio
async def test_save_session_to_memory_callback_logs_and_swallows_errors() -> None:
    """A failing background save logs a warning but never raises."""
    from slack_orchestrator.callbacks.session_memory import (
        drain_pending_saves,
        save_session_to_memory_callback,
    )

    callback_context = MagicMock()
    memory_service = MagicMock()
    memory_service.add_session_to_memory = AsyncMock(
        side_effect=RuntimeError("supabase down")
    )
    callback_context._invocation_context.memory_service = memory_service
    callback_context._invocation_context.session = SimpleNamespace(
        app_name="slack_orchestrator",
        user_id="user@example.com",
        id="session-failing",
    )

    save_session_to_memory_callback(callback_context)
    # Must not raise even though the save fails.
    await drain_pending_saves(timeout=5.0)
    memory_service.add_session_to_memory.assert_awaited_once()  # nosec
