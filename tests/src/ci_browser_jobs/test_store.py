"""Unit tests for CiBrowserJobStore."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from src.ci_browser_jobs.store import TABLE, CiBrowserJobStore


def _make_store(client: MagicMock) -> CiBrowserJobStore:
    """Construct a store bypassing __init__'s settings/network setup."""
    store = CiBrowserJobStore.__new__(CiBrowserJobStore)
    store._client = client  # noqa: SLF001
    store._heartbeat_client = client  # noqa: SLF001
    store._poll_client = client  # noqa: SLF001
    return store


@pytest.mark.asyncio
async def test_claim_next_returns_job_when_claimed() -> None:
    client = MagicMock()
    client.rpc.return_value.execute.return_value = SimpleNamespace(
        data={"id": "job-1", "force_agent": "discovery_agent", "prompt": "explore"}
    )
    store = _make_store(client)

    job = await store.claim_next()

    assert job == {  # nosec
        "id": "job-1",
        "force_agent": "discovery_agent",
        "prompt": "explore",
    }
    client.rpc.assert_called_once_with("ci_browser_jobs_claim_next", {})


@pytest.mark.asyncio
async def test_claim_next_returns_none_when_no_pending_job() -> None:
    client = MagicMock()
    client.rpc.return_value.execute.return_value = SimpleNamespace(data=None)
    store = _make_store(client)

    assert await store.claim_next() is None  # nosec


@pytest.mark.asyncio
async def test_claim_next_returns_none_when_row_has_no_id() -> None:
    """A composite ROWTYPE with no matching row may come back as an
    all-null dict rather than a bare None — must still be treated as empty."""
    client = MagicMock()
    client.rpc.return_value.execute.return_value = SimpleNamespace(
        data={"id": None, "force_agent": None}
    )
    store = _make_store(client)

    assert await store.claim_next() is None  # nosec


@pytest.mark.asyncio
async def test_claim_next_accepts_list_encoded_rpc_row() -> None:
    client = MagicMock()
    client.rpc.return_value.execute.return_value = SimpleNamespace(
        data=[{"id": "job-1", "force_agent": "discovery_agent"}]
    )
    store = _make_store(client)

    assert await store.claim_next() == {  # nosec
        "id": "job-1",
        "force_agent": "discovery_agent",
    }


def test_claim_next_sync_uses_poll_client() -> None:
    client = MagicMock()
    client.rpc.return_value.execute.return_value = SimpleNamespace(
        data={"id": "job-1", "force_agent": "discovery_agent"}
    )
    store = _make_store(client)

    assert store.claim_next_sync() == {  # nosec
        "id": "job-1",
        "force_agent": "discovery_agent",
    }
    client.rpc.assert_called_once_with("ci_browser_jobs_claim_next", {})


def test_heartbeat_updates_running_row_only() -> None:
    client = MagicMock()
    client.table.return_value.update.return_value.eq.return_value.eq.return_value.execute.return_value = SimpleNamespace(
        data=[{"id": "job-1"}]
    )
    store = _make_store(client)

    with patch("src.ci_browser_jobs.store._utc_now_iso", return_value="ts"):
        assert store.heartbeat("job-1") is True  # nosec

    client.table.assert_called_once_with(TABLE)
    update = client.table.return_value.update
    update.assert_called_once_with({"updated_at": "ts"}, count="exact")
    first_eq = update.return_value.eq
    first_eq.assert_called_once_with("id", "job-1")
    first_eq.return_value.eq.assert_called_once_with("status", "running")


def test_heartbeat_returns_false_when_row_is_no_longer_running() -> None:
    client = MagicMock()
    client.table.return_value.update.return_value.eq.return_value.eq.return_value.execute.return_value = SimpleNamespace(
        data=[],
        count=0,
    )
    store = _make_store(client)

    with patch("src.ci_browser_jobs.store._utc_now_iso", return_value="ts"):
        assert store.heartbeat("job-1") is False  # nosec


def test_heartbeat_prefers_exact_count_over_empty_returning() -> None:
    client = MagicMock()
    client.table.return_value.update.return_value.eq.return_value.eq.return_value.execute.return_value = SimpleNamespace(
        data=[],
        count=1,
    )
    store = _make_store(client)

    with patch("src.ci_browser_jobs.store._utc_now_iso", return_value="ts"):
        assert store.heartbeat("job-1") is True  # nosec


def test_is_running_reads_status() -> None:
    client = MagicMock()
    client.table.return_value.select.return_value.eq.return_value.limit.return_value.execute.return_value = SimpleNamespace(
        data=[{"status": "running"}]
    )
    store = _make_store(client)

    assert store.is_running("job-1") is True  # nosec
    client.table.return_value.select.assert_called_once_with("status")


def test_is_running_false_after_builder_stop() -> None:
    client = MagicMock()
    client.table.return_value.select.return_value.eq.return_value.limit.return_value.execute.return_value = SimpleNamespace(
        data=[{"status": "cancelled"}]
    )
    store = _make_store(client)

    assert store.is_running("job-1") is False  # nosec


def test_cancel_running_sync_updates_running_row_only() -> None:
    client = MagicMock()
    client.table.return_value.update.return_value.eq.return_value.eq.return_value.execute.return_value = SimpleNamespace(
        data=[{"id": "job-1"}],
        count=1,
    )
    store = _make_store(client)

    with patch("src.ci_browser_jobs.store._utc_now_iso", return_value="ts"):
        assert (
            store.cancel_running_sync(
                "job-1", result_text="Stopped: stage already completed"
            )
            is True
        )  # nosec

    update = client.table.return_value.update
    update.assert_called_once_with(
        {
            "status": "cancelled",
            "result_text": "Stopped: stage already completed",
            "updated_at": "ts",
        },
        count="exact",
    )


@pytest.mark.asyncio
async def test_mark_done_updates_status_and_result_text() -> None:
    client = MagicMock()
    store = _make_store(client)

    with patch("src.ci_browser_jobs.store._utc_now_iso", return_value="ts"):
        await store.mark_done("job-1", status="completed", result_text="all good")

    client.table.assert_called_once_with(TABLE)
    update = client.table.return_value.update
    update.assert_called_once_with(
        {
            "status": "completed",
            "result_text": "all good",
            "updated_at": "ts",
        }
    )
    first_eq = update.return_value.eq
    first_eq.assert_called_once_with("id", "job-1")
    first_eq.return_value.eq.assert_called_once_with("status", "running")


@pytest.mark.asyncio
async def test_fail_running_delegates_to_mark_done() -> None:
    client = MagicMock()
    store = _make_store(client)

    with patch("src.ci_browser_jobs.store._utc_now_iso", return_value="ts"):
        await store.fail_running("job-1", result_text="redeploying")

    update = client.table.return_value.update
    update.assert_called_once_with(
        {
            "status": "failed",
            "result_text": "redeploying",
            "updated_at": "ts",
        }
    )
    first_eq = update.return_value.eq
    first_eq.assert_called_once_with("id", "job-1")
    first_eq.return_value.eq.assert_called_once_with("status", "running")


@pytest.mark.asyncio
async def test_mark_interrupted_updates_running_row() -> None:
    client = MagicMock()
    chain = client.table.return_value.update.return_value
    chain.eq.return_value.eq.return_value.not_.is_.return_value.not_.is_.return_value.execute.return_value = SimpleNamespace(
        count=1, data=[{"id": "job-1"}]
    )
    store = _make_store(client)

    with patch("src.ci_browser_jobs.store._utc_now_iso", return_value="ts"):
        await store.mark_interrupted("job-1")

    update = client.table.return_value.update
    update.assert_called_once_with(
        {"status": "interrupted", "updated_at": "ts"},
        count="exact",
    )
    first_eq = update.return_value.eq
    first_eq.assert_called_once_with("id", "job-1")
    status_eq = first_eq.return_value.eq
    status_eq.assert_called_once_with("status", "running")
    not_session = status_eq.return_value.not_.is_
    not_session.assert_called_once_with("session_id", "null")
    not_session.return_value.not_.is_.assert_called_once_with("user_id", "null")


@pytest.mark.asyncio
async def test_mark_interrupted_fails_running_row_without_session() -> None:
    client = MagicMock()
    interrupt_execute = MagicMock(return_value=SimpleNamespace(count=0, data=[]))
    fail_execute = MagicMock(
        return_value=SimpleNamespace(count=1, data=[{"id": "job-1"}])
    )
    not_user = MagicMock()
    not_user.execute = interrupt_execute
    not_session = MagicMock()
    not_session.not_.is_.return_value = not_user
    status_eq = MagicMock()
    status_eq.not_.is_.return_value = not_session
    status_eq.execute = fail_execute
    id_eq = MagicMock()
    id_eq.eq.return_value = status_eq
    update = MagicMock()
    update.eq.return_value = id_eq
    client.table.return_value.update.return_value = update
    store = _make_store(client)

    with patch("src.ci_browser_jobs.store._utc_now_iso", return_value="ts"):
        await store.mark_interrupted("job-1")

    payloads = [
        call.args[0] for call in client.table.return_value.update.call_args_list
    ]
    assert {"status": "interrupted", "updated_at": "ts"} in payloads
    assert {
        "status": "failed",
        "result_text": "Interrupted before a session was saved.",
        "updated_at": "ts",
    } in payloads


@pytest.mark.asyncio
async def test_save_session_only_writes_running_rows() -> None:
    client = MagicMock()
    chain = client.table.return_value.update.return_value
    chain.eq.return_value.eq.return_value.execute.return_value = SimpleNamespace(
        count=1, data=[{"id": "job-1"}]
    )
    store = _make_store(client)

    with patch("src.ci_browser_jobs.store._utc_now_iso", return_value="ts"):
        saved = await store.save_session("job-1", user_id="u1", session_id="s1")

    assert saved is True
    update = client.table.return_value.update
    update.assert_called_once_with(
        {"user_id": "u1", "session_id": "s1", "updated_at": "ts"},
        count="exact",
    )
    first_eq = update.return_value.eq
    first_eq.assert_called_once_with("id", "job-1")
    first_eq.return_value.eq.assert_called_once_with("status", "running")


@pytest.mark.asyncio
async def test_save_session_returns_false_when_row_is_not_running() -> None:
    client = MagicMock()
    chain = client.table.return_value.update.return_value
    chain.eq.return_value.eq.return_value.execute.return_value = SimpleNamespace(
        count=0, data=[]
    )
    store = _make_store(client)

    with patch("src.ci_browser_jobs.store._utc_now_iso", return_value="ts"):
        saved = await store.save_session("job-1", user_id="u1", session_id="s1")

    assert saved is False
    client = MagicMock()
    store = _make_store(client)
    progress = {"kind": "thinking", "current": "Checking specs", "steps": []}

    await store.update_progress("job-1", progress)

    client.table.assert_called_once_with(TABLE)
    update = client.table.return_value.update
    update.assert_called_once_with({"progress": progress})
    first_eq = update.return_value.eq
    first_eq.assert_called_once_with("id", "job-1")
    first_eq.return_value.eq.assert_called_once_with("status", "running")


def test_list_by_review_cycle_filters_dashboard_json() -> None:
    client = MagicMock()
    client.table.return_value.select.return_value.filter.return_value.filter.return_value.execute.return_value = SimpleNamespace(
        data=[
            {"id": "code", "status": "completed", "dashboard": {"kind": "code_review"}},
            {"id": "", "status": "pending"},
        ]
    )
    store = _make_store(client)
    jobs = store.list_by_review_cycle(correlation_id="pipe-1", cycle="2")
    assert [job["id"] for job in jobs] == ["code"]
    table = client.table
    table.assert_called_once_with(TABLE)
    select = table.return_value.select
    select.assert_called_once_with("id,status,dashboard,result_text,force_agent")
    first_filter = select.return_value.filter
    first_filter.assert_called_once_with("dashboard->>correlation_id", "eq", "pipe-1")
    second_filter = first_filter.return_value.filter
    second_filter.assert_called_once_with("dashboard->>cycle", "eq", "2")
