"""In-memory and mocked-Supabase store for Slack in-flight turns."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

from slack_app.in_flight import (
    STATUS_INTERRUPTED,
    STATUS_RUNNING,
    TABLE,
    InFlightTurn,
    InMemoryInFlightStore,
    SupabaseInFlightStore,
)


def _turn(**overrides: object) -> InFlightTurn:
    data = {
        "thread_ts": "111.1",
        "channel_id": "C1",
        "session_id": "111.1",
        "user_id": "thread-C1",
        "slack_user_id": "U1",
        "status": STATUS_RUNNING,
    }
    data.update(overrides)
    return InFlightTurn(**data)  # type: ignore[arg-type]


def test_memory_store_insert_read_and_claim() -> None:
    store = InMemoryInFlightStore()
    turn = _turn()
    store.upsert(turn)

    got = store.get("111.1")
    assert got is not None
    assert got.session_id == "111.1"
    assert store.is_owned("111.1")

    store.mark_running_interrupted("local")
    assert store.get("111.1") is not None
    assert store.get("111.1").status == STATUS_INTERRUPTED

    claimed = store.claim_interrupted()
    assert len(claimed) == 1
    assert claimed[0].status == STATUS_RUNNING
    store.delete("111.1")
    assert store.get("111.1") is None


def test_mark_running_interrupted_skips_other_replica() -> None:
    store = InMemoryInFlightStore()
    store.upsert(_turn(owner_id="pod-a"))
    store.upsert(_turn(thread_ts="222.2", owner_id="pod-b"))
    store.mark_running_interrupted("pod-a")
    assert store.get("111.1").status == STATUS_INTERRUPTED
    assert store.get("222.2").status == STATUS_RUNNING


def test_request_stop_and_auth_update_do_not_wipe_stream() -> None:
    store = InMemoryInFlightStore()
    store.upsert(_turn(stream_ts="s1", stream_text="hello", owner_id="pod-a"))
    assert store.request_stop("111.1", "U9") is True
    store.update_auth_context("111.1", {"access_level": "write"})
    store.update_plan_ts("111.1", "p1")
    row = store.get("111.1")
    assert row is not None
    assert row.stream_ts == "s1"
    assert row.stream_text == "hello"
    assert row.stop_requested is True
    assert row.stop_requested_by == "U9"
    assert row.auth_context == {"access_level": "write"}
    assert row.plan_ts == "p1"


def test_claim_interrupted_sets_owner_id() -> None:
    store = InMemoryInFlightStore()
    store.upsert(_turn(status=STATUS_INTERRUPTED, owner_id="old"))
    claimed = store.claim_interrupted("new")
    assert len(claimed) == 1
    assert claimed[0].owner_id == "new"
    assert claimed[0].status == STATUS_RUNNING


def test_supabase_store_claim_updates_interrupted_rows() -> None:
    client = MagicMock()
    store = SupabaseInFlightStore.__new__(SupabaseInFlightStore)
    store._client = client  # noqa: SLF001
    client.table.return_value.select.return_value.eq.return_value.execute.return_value = SimpleNamespace(
        data=[
            {
                "thread_ts": "111.1",
                "channel_id": "C1",
                "session_id": "111.1",
                "user_id": "thread-C1",
                "status": STATUS_INTERRUPTED,
            }
        ]
    )
    client.table.return_value.update.return_value.eq.return_value.eq.return_value.execute.return_value = SimpleNamespace(
        data=[
            {
                "thread_ts": "111.1",
                "channel_id": "C1",
                "session_id": "111.1",
                "user_id": "thread-C1",
                "status": STATUS_RUNNING,
            }
        ]
    )

    claimed = store.claim_interrupted()

    assert len(claimed) == 1
    assert claimed[0].thread_ts == "111.1"
    client.table.assert_called_with(TABLE)


def test_supabase_upsert_retries_without_new_columns() -> None:
    client = MagicMock()
    store = SupabaseInFlightStore.__new__(SupabaseInFlightStore)
    store._client = client  # noqa: SLF001
    upsert = client.table.return_value.upsert.return_value
    upsert.execute.side_effect = [
        RuntimeError("column owner_id does not exist"),
        SimpleNamespace(data=[{}]),
    ]

    store.upsert(_turn(owner_id="pod-a", plan_ts="p1", stop_requested=True))

    assert client.table.return_value.upsert.call_count == 2
    legacy = client.table.return_value.upsert.call_args_list[1].args[0]
    assert "owner_id" not in legacy
    assert "plan_ts" not in legacy
    assert "stop_requested" not in legacy
    assert legacy["thread_ts"] == "111.1"
    assert legacy["status"] == STATUS_RUNNING


def test_supabase_mark_falls_back_to_all_running_when_owner_filter_fails() -> None:
    client = MagicMock()
    store = SupabaseInFlightStore.__new__(SupabaseInFlightStore)
    store._client = client  # noqa: SLF001
    table = client.table.return_value
    scoped = MagicMock()
    scoped.eq.return_value = scoped
    scoped.execute.side_effect = RuntimeError("column owner_id does not exist")
    unscoped = MagicMock()
    unscoped.eq.return_value = unscoped
    unscoped.execute.return_value = SimpleNamespace(data=[])
    table.update.side_effect = [scoped, unscoped]

    store.mark_running_interrupted("pod-a")

    unscoped.execute.assert_called_once()
    unscoped.eq.assert_called_with("status", STATUS_RUNNING)


def test_supabase_claim_retries_without_owner_id_when_column_missing() -> None:
    client = MagicMock()
    store = SupabaseInFlightStore.__new__(SupabaseInFlightStore)
    store._client = client  # noqa: SLF001
    row = {
        "thread_ts": "111.1",
        "channel_id": "C1",
        "session_id": "111.1",
        "user_id": "thread-C1",
        "status": STATUS_RUNNING,
    }
    client.table.return_value.select.return_value.eq.return_value.execute.return_value = SimpleNamespace(
        data=[{**row, "status": STATUS_INTERRUPTED}]
    )
    execute = client.table.return_value.update.return_value.eq.return_value.eq.return_value.execute
    execute.side_effect = [
        RuntimeError("column owner_id does not exist"),
        SimpleNamespace(data=[row]),
    ]

    claimed = store.claim_interrupted("pod-b")

    assert len(claimed) == 1
    assert claimed[0].thread_ts == "111.1"
    assert execute.call_count == 2


def test_memory_store_delete_stale_drops_old_rows_only() -> None:
    store = InMemoryInFlightStore()
    store.upsert(_turn(thread_ts="fresh.1"))
    store.upsert(_turn(thread_ts="old.1"))
    store.rows["old.1"].updated_at = (
        datetime.now(UTC) - timedelta(hours=2)
    ).isoformat()
    deleted = store.delete_stale(max_age_seconds=60)
    assert deleted == 1
    assert store.get("fresh.1") is not None
    assert store.get("old.1") is None


def test_memory_store_delete_stale_keeps_unparseable_timestamps() -> None:
    store = InMemoryInFlightStore()
    store.upsert(_turn(thread_ts="111.1"))
    store.rows["111.1"].updated_at = "not-a-timestamp"
    assert store.delete_stale(max_age_seconds=1) == 0
    assert store.get("111.1") is not None


def test_supabase_store_delete_stale_filters_on_updated_at() -> None:
    client = MagicMock()
    store = SupabaseInFlightStore.__new__(SupabaseInFlightStore)
    store._client = client  # noqa: SLF001
    delete = client.table.return_value.delete.return_value
    delete.lt.return_value.execute.return_value = SimpleNamespace(
        data=[{"thread_ts": "old.1"}]
    )

    deleted = store.delete_stale(3600)

    assert deleted == 1
    delete.lt.assert_called_once()
    cutoff = delete.lt.call_args.args[1]
    assert delete.lt.call_args.args[0] == "updated_at"
    parsed = datetime.fromisoformat(cutoff)
    assert parsed.tzinfo is not None
