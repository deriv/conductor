"""Unit tests for incremental/batch dump behaviour (rework-slack-dump-incremental)."""

from __future__ import annotations

import time

from bughunt_agent.tools.slack_dump import (
    _append_dump_file,
    _collect_batch,
    _decode_cursor,
    _encode_cursor,
    _file_notes,
    fetch_channel_dump,
)


def test_cursor_round_trip():
    state = {
        "channel_id": "C123",
        "transcript_id": "tx-1",
        "path": "/tmp/dump.txt",
        "messages_so_far": 40,
        "slack_cursor": "abc",
        "oldest": "100.0",
    }
    encoded = _encode_cursor(state)
    assert _decode_cursor(encoded) == state
    assert _decode_cursor("") == {}


def test_file_notes_placeholder_and_cached_merge():
    msg = {
        "files": [
            {"id": "F1", "name": "a.png", "mimetype": "image/png"},
            {"name": "clip.mp4", "mimetype": "video/mp4"},
        ]
    }
    assert _file_notes(msg) == [
        "[Image: a.png (file:F1)]",
        "[Video: clip.mp4]",
    ]
    assert _file_notes(msg, image_notes={"F1": "red banner"}) == [
        "[Image: a.png (file:F1) -> red banner]",
        "[Video: clip.mp4]",
    ]


def test_collect_batch_respects_max_messages_and_cursor(monkeypatch):
    pages = [
        {
            "messages": [
                {
                    "type": "message",
                    "ts": f"1000.{i:06d}",
                    "user": "U1",
                    "text": f"m{i}",
                }
                for i in range(3, 0, -1)  # newest-first like Slack
            ],
            "response_metadata": {"next_cursor": "page2"},
        },
        {
            "messages": [
                {"type": "message", "ts": "1000.000004", "user": "U1", "text": "m4"},
            ],
            "response_metadata": {},
        },
    ]
    calls: list[dict] = []

    class _Client:
        def conversations_history(self, **kwargs):
            calls.append(kwargs)
            return pages[len(calls) - 1]

    ordered, next_cursor, exhausted = _collect_batch(
        _Client(),  # type: ignore[arg-type]
        "C1",
        oldest=None,
        cursor=None,
        max_messages=3,
    )
    assert len([m for m in ordered if not m.get("_is_thread_reply")]) == 3
    assert next_cursor == "page2"
    assert exhausted is False
    assert [m["text"] for m in ordered] == ["m1", "m2", "m3"]


def test_collect_batch_dedupes_thread_broadcast_in_history():
    """A reply also sent to channel appears in history and replies — once only."""
    parent_ts = "1000.000001"
    reply_ts = "1000.000002"

    class _Client:
        def conversations_history(self, **kwargs):
            return {
                "messages": [
                    {
                        "type": "message",
                        "ts": reply_ts,
                        "thread_ts": parent_ts,
                        "subtype": "thread_broadcast",
                        "user": "U2",
                        "text": "broadcast",
                        "reply_count": 0,
                    },
                    {
                        "type": "message",
                        "ts": parent_ts,
                        "user": "U1",
                        "text": "parent",
                        "reply_count": 1,
                    },
                ],
                "response_metadata": {},
            }

        def conversations_replies(self, **kwargs):
            return {
                "messages": [
                    {
                        "type": "message",
                        "ts": parent_ts,
                        "user": "U1",
                        "text": "parent",
                    },
                    {
                        "type": "message",
                        "ts": reply_ts,
                        "thread_ts": parent_ts,
                        "user": "U2",
                        "text": "broadcast",
                    },
                ],
            }

    ordered, _, exhausted = _collect_batch(
        _Client(),  # type: ignore[arg-type]
        "C1",
        oldest=None,
        cursor=None,
        max_messages=10,
    )
    assert exhausted is True
    assert [m["ts"] for m in ordered] == [parent_ts, reply_ts]
    assert ordered[1].get("_is_thread_reply") is True


def test_upsert_messages_dedupes_duplicate_ts_in_batch():
    from bughunt_agent.store import BughuntStore

    class _Table:
        def __init__(self, store):
            self.store = store

        def upsert(self, rows, on_conflict=None):
            self.store["payload"] = rows
            self.store["on_conflict"] = on_conflict
            return self

        def execute(self):
            return type("R", (), {"data": self.store["payload"]})()

    class _Client:
        def __init__(self):
            self.store: dict = {}

        def table(self, name):
            assert name == "slack_messages"
            return _Table(self.store)

    import bughunt_agent.store as store_mod

    original = store_mod.supabase_with_retry
    store_mod.supabase_with_retry = lambda fn, name: fn()
    try:
        client = _Client()
        store = BughuntStore(client=client)  # type: ignore[arg-type]
        out = store.upsert_messages(
            "C1",
            [
                {"ts": "1.0", "text": "first"},
                {"ts": "1.0", "text": "second"},
                {"ts": "2.0", "text": "other"},
                {"ts": "", "text": "skip"},
            ],
        )
    finally:
        store_mod.supabase_with_retry = original

    assert [r["ts"] for r in client.store["payload"]] == ["1.0", "2.0"]
    assert client.store["payload"][0]["text"] == "second"
    assert client.store["on_conflict"] == "channel_id,ts"
    assert len(out) == 2


def test_advance_watermark_merges_bounds():
    from bughunt_agent.store import BughuntStore

    class _Table:
        def __init__(self, name, store):
            self.name = name
            self.store = store
            self._ops = []

        def select(self, *a, **k):
            return self

        def eq(self, *a, **k):
            return self

        def limit(self, *a, **k):
            return self

        def upsert(self, row, on_conflict=None):
            self.store["upsert"] = row
            return self

        def execute(self):
            if self.name == "slack_channel_sync" and "upsert" not in self.store:
                existing = self.store.get("existing")
                return type("R", (), {"data": [existing] if existing else []})()
            return type("R", (), {"data": [self.store.get("upsert") or {}]})()

    class _Client:
        def __init__(self):
            self.store = {
                "existing": {
                    "channel_id": "C1",
                    "channel_name": "ch",
                    "oldest_ts": "100.0",
                    "latest_ts": "200.0",
                }
            }

        def table(self, name):
            return _Table(name, self.store)

    store = BughuntStore(client=_Client())  # type: ignore[arg-type]
    # Monkeypatch supabase_with_retry to just call the fn
    import bughunt_agent.store as store_mod

    original = store_mod.supabase_with_retry
    store_mod.supabase_with_retry = lambda fn, name: fn()
    try:
        row = store.advance_watermark(
            channel_id="C1",
            channel_name="ch",
            oldest_ts="150.0",
            latest_ts="250.0",
        )
    finally:
        store_mod.supabase_with_retry = original

    assert row["oldest_ts"] == "100.0"  # keep earlier floor
    assert row["latest_ts"] == "250.0"  # advance watermark


def test_resume_skips_already_appended_lines(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "bughunt_agent.tools.slack_dump.settings.SLACK_BOT_TOKEN", "xoxb-test"
    )
    monkeypatch.setattr(
        "bughunt_agent.tools.slack_dump.settings.BUGHUNT_DUMP_CALL_BUDGET_S", 90.0
    )
    dump_path = tmp_path / "dump.txt"
    dump_path.write_text("# header\n\n", encoding="utf-8")
    appended: list[str] = []

    monkeypatch.setattr(
        "bughunt_agent.tools.slack_dump._write_dump_file",
        lambda filename, content: str(dump_path),
    )
    monkeypatch.setattr(
        "bughunt_agent.tools.slack_dump._append_dump_file",
        lambda path, content: appended.append(content),
    )
    monkeypatch.setattr(
        "bughunt_agent.tools.slack_dump._finalize_dump_header", lambda *a, **k: None
    )

    class _FakeSlackClient:
        def __init__(self, token: str) -> None:
            self.token = token

        def auth_test(self) -> dict:
            return {"url": "https://example.slack.com/", "team_id": "T1"}

        def conversations_info(self, channel: str) -> dict:
            return {"channel": {"name": "ch"}}

        def conversations_history(self, **kwargs) -> dict:
            return {
                "messages": [
                    {"type": "message", "ts": "100.1", "user": "U1", "text": "old"},
                    {"type": "message", "ts": "100.2", "user": "U1", "text": "new"},
                ],
                "response_metadata": {},
            }

        def users_info(self, user: str) -> dict:
            return {"user": {"profile": {"display_name": "A", "email": "a@x.com"}}}

    class _FakeStore:
        def __init__(self) -> None:
            self._row = {"id": "tx-1", "last_appended_ts": "100.1"}

        def create_transcript(self, **kwargs) -> dict:
            return {"id": "tx-1"}

        def get_transcript(self, transcript_id: str) -> dict:
            return self._row

        def update_transcript(self, transcript_id: str, patch: dict) -> dict:
            self._row.update(patch)
            return self._row

        def get_sync_state(self, channel_id: str):
            return None

        def upsert_messages(self, channel_id: str, rows: list) -> list:
            return rows

        def advance_watermark(self, **kwargs) -> dict:
            return kwargs

        def get_image_notes(self, file_ids: list) -> dict:
            return {}

        def get_messages_window(self, *a, **k) -> list:
            return []

    monkeypatch.setattr("bughunt_agent.tools.slack_dump.WebClient", _FakeSlackClient)
    monkeypatch.setattr(
        "bughunt_agent.tools.slack_dump.get_bughunt_store", lambda: _FakeStore()
    )
    monkeypatch.setattr(
        "bughunt_agent.tools.slack_dump.current_session_name", lambda: None
    )

    # Resume path: encode a cursor that already has last_appended_ts on the transcript
    cursor = _encode_cursor(
        {
            "channel_id": "C0TESTCHANNEL1",
            "channel_name": "ch",
            "transcript_id": "tx-1",
            "path": str(dump_path),
            "stamp": "20260101T000000Z",
            "messages_so_far": 0,
            "oldest": None,
            "slack_cursor": None,
            "base_url": "https://example.slack.com/",
            "team_id": "T1",
            "days": 0,
        }
    )
    result = fetch_channel_dump(channel="C0TESTCHANNEL1", cursor=cursor)
    assert result["done"] is True
    assert len(appended) == 1
    assert "new" in appended[0]
    assert "old" not in appended[0]


def test_time_budget_early_return(monkeypatch):
    monkeypatch.setattr(
        "bughunt_agent.tools.slack_dump.settings.SLACK_BOT_TOKEN", "xoxb-test"
    )
    # Tiny budget so the second history page trips the deadline.
    monkeypatch.setattr(
        "bughunt_agent.tools.slack_dump.settings.BUGHUNT_DUMP_CALL_BUDGET_S", 0.01
    )
    monkeypatch.setattr(
        "bughunt_agent.tools.slack_dump._write_dump_file",
        lambda filename, content: "/tmp/dump.txt",
    )
    monkeypatch.setattr(
        "bughunt_agent.tools.slack_dump._append_dump_file", lambda *a, **k: None
    )
    monkeypatch.setattr(
        "bughunt_agent.tools.slack_dump._finalize_dump_header", lambda *a, **k: None
    )

    call_n = {"n": 0}

    class _FakeSlackClient:
        def __init__(self, token: str) -> None:
            self.token = token

        def auth_test(self) -> dict:
            return {"url": "https://example.slack.com/", "team_id": "T1"}

        def conversations_info(self, channel: str) -> dict:
            return {"channel": {"name": "ch"}}

        def conversations_history(self, **kwargs) -> dict:
            call_n["n"] += 1
            time.sleep(0.02)
            return {
                "messages": [
                    {
                        "type": "message",
                        "ts": f"1000.{call_n['n']:06d}",
                        "user": "U1",
                        "text": f"m{call_n['n']}",
                    }
                ],
                "response_metadata": {"next_cursor": f"c{call_n['n']}"},
            }

        def users_info(self, user: str) -> dict:
            return {"user": {"profile": {"display_name": "A", "email": ""}}}

    class _FakeStore:
        def __init__(self) -> None:
            self._row = {"id": "tx-1", "last_appended_ts": None}

        def create_transcript(self, **kwargs) -> dict:
            return {"id": "tx-1"}

        def get_transcript(self, transcript_id: str) -> dict:
            return self._row

        def update_transcript(self, transcript_id: str, patch: dict) -> dict:
            self._row.update(patch)
            return self._row

        def get_sync_state(self, channel_id: str):
            return None

        def upsert_messages(self, channel_id: str, rows: list) -> list:
            return rows

        def advance_watermark(self, **kwargs) -> dict:
            return kwargs

        def get_image_notes(self, file_ids: list) -> dict:
            return {}

        def get_messages_window(self, *a, **k) -> list:
            return []

    monkeypatch.setattr("bughunt_agent.tools.slack_dump.WebClient", _FakeSlackClient)
    monkeypatch.setattr(
        "bughunt_agent.tools.slack_dump.get_bughunt_store", lambda: _FakeStore()
    )
    monkeypatch.setattr(
        "bughunt_agent.tools.slack_dump.current_session_name", lambda: "sess"
    )

    result = fetch_channel_dump(channel="C0TESTCHANNEL1", max_messages=400)
    assert result["done"] is False
    assert result["next_cursor"]
    decoded = _decode_cursor(result["next_cursor"])
    assert decoded["transcript_id"] == "tx-1"
    assert decoded["slack_cursor"]


def test_append_dump_file_local(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "bughunt_agent.tools.slack_dump.current_session_name", lambda: None
    )
    path = tmp_path / "d.txt"
    path.write_text("a\n", encoding="utf-8")
    _append_dump_file(str(path), "b\n")
    assert path.read_text(encoding="utf-8") == "a\nb\n"
