"""Tests for bughunt Supabase persistence."""

from __future__ import annotations

from typing import Any

from bughunt_agent.store import BughuntStore


class _Response:
    def __init__(self, data: list[dict[str, Any]]) -> None:
        self.data = data


class _FakeQuery:
    def __init__(
        self, table: str, calls: list[tuple[str, str, Any]], response: _Response
    ) -> None:
        self._table = table
        self._calls = calls
        self._response = response

    def select(self, columns: str) -> _FakeQuery:
        self._calls.append(("select", self._table, columns))
        return self

    def insert(self, payload: Any) -> _FakeQuery:
        self._calls.append(("insert", self._table, payload))
        return self

    def update(self, payload: dict[str, Any]) -> _FakeQuery:
        self._calls.append(("update", self._table, payload))
        return self

    def delete(self) -> _FakeQuery:
        self._calls.append(("delete", self._table, None))
        return self

    def eq(self, column: str, value: Any) -> _FakeQuery:
        self._calls.append(("eq", self._table, (column, value)))
        return self

    def limit(self, count: int) -> _FakeQuery:
        self._calls.append(("limit", self._table, count))
        return self

    def order(self, column: str, desc: bool = False) -> _FakeQuery:
        self._calls.append(("order", self._table, (column, desc)))
        return self

    def execute(self) -> _Response:
        self._calls.append(("execute", self._table, None))
        return self._response


class _FakeClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, Any]] = []
        self.responses: dict[str, _Response] = {
            "bughunt_transcripts": _Response(
                [{"id": "tx-1", "slack_channel_id": "C123"}]
            ),
            "bughunt_tasks": _Response([{"id": "task-1", "bug_name": "Crash"}]),
        }

    def table(self, table: str) -> _FakeQuery:
        return _FakeQuery(table, self.calls, self.responses[table])


def test_create_transcript_inserts_expected_row() -> None:
    client = _FakeClient()
    store = BughuntStore(client=client)  # type: ignore[arg-type]

    row = store.create_transcript(
        session_id="sess-1",
        slack_channel_id="C123",
        slack_channel_name="qa_bughunt_2",
        slack_thread_ts="111.222",
        requested_by="user@example.com",
        lookback_days=7,
        message_count=3,
        transcript_text="full transcript",
        preview_text="preview",
        executor_dump_path="/workspace/exec/sess/bughunt_dumps/dump.txt",
    )

    insert_call = next(call for call in client.calls if call[0] == "insert")
    assert row["id"] == "tx-1"
    assert insert_call[1] == "bughunt_transcripts"
    assert insert_call[2]["slack_channel_id"] == "C123"
    assert insert_call[2]["transcript_text"] == "full transcript"


def test_list_tasks_filters_by_channel_and_status() -> None:
    client = _FakeClient()
    client.responses["bughunt_tasks"] = _Response(
        [{"id": "task-1", "bug_name": "Crash", "channel_id": "C123"}]
    )
    store = BughuntStore(client=client)  # type: ignore[arg-type]

    rows = store.list_tasks("C123", status="to_do")

    assert rows == [{"id": "task-1", "bug_name": "Crash", "channel_id": "C123"}]
    assert ("eq", "bughunt_tasks", ("channel_id", "C123")) in client.calls
    assert ("eq", "bughunt_tasks", ("status", "to_do")) in client.calls
    assert ("order", "bughunt_tasks", ("created_at", True)) in client.calls


def test_get_task_by_id_returns_row_without_channel_filter() -> None:
    client = _FakeClient()
    client.responses["bughunt_tasks"] = _Response(
        [{"id": "task-1", "priority": "P0", "bug_domain": "web"}]
    )
    store = BughuntStore(client=client)  # type: ignore[arg-type]

    row = store.get_task_by_id("task-1")

    assert row == {"id": "task-1", "priority": "P0", "bug_domain": "web"}
    assert ("eq", "bughunt_tasks", ("id", "task-1")) in client.calls
    assert not any(
        call[0] == "eq" and call[2][0] == "channel_id" for call in client.calls
    )


def test_get_task_by_id_returns_none_when_no_row_matches() -> None:
    client = _FakeClient()
    client.responses["bughunt_tasks"] = _Response([])
    store = BughuntStore(client=client)  # type: ignore[arg-type]

    row = store.get_task_by_id("missing-task")

    assert row is None
