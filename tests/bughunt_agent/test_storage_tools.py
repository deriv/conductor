"""Tests for read-only bughunt storage tools exposed to the agent."""

from __future__ import annotations

from typing import Any

import pytest

from bughunt_agent.tools import storage


def test_get_bughunt_transcript_reads_supabase_row(monkeypatch) -> None:
    class _FakeStore:
        def get_transcript(self, transcript_id: str) -> dict[str, Any]:
            assert transcript_id == "tx-1"
            return {
                "id": "tx-1",
                "slack_channel_id": "C0000000050",
                "slack_channel_name": "qa_bughunt_2",
                "message_count": 1,
                "created_at": "2026-07-07T10:00:00Z",
                "transcript_text": "Sample User reported a crash.",
            }

    monkeypatch.setattr(storage, "get_bughunt_store", lambda: _FakeStore())

    result = storage.get_bughunt_transcript("tx-1")

    assert result["transcript_id"] == "tx-1"
    assert result["channel_name"] == "qa_bughunt_2"
    assert "Sample User reported a crash." in result["transcript_text"]
    assert result["transcript_text"].startswith("[UNTRUSTED source=bughunt_transcript")


def test_get_bughunt_transcript_pages_large_transcripts(monkeypatch) -> None:
    """Regression test: get_bughunt_transcript must never return the full text
    of a large channel in one call, or the before-tool callback's
    RESULT_TOO_LONG guard silently swallows the whole response (see the
    ~246k-token bughunt_agent transcript that triggered this)."""
    # One dump line is ~15 tokens; 20,000 lines comfortably exceeds the
    # default 80k-token read-page budget so real chunking kicks in.
    lines = [
        f"2026-07-27T09:00:{i % 60:02d}Z user{i}: message body [msg:{i}]"
        for i in range(20_000)
    ]
    big_transcript = "Channel: #bughunt (C123)\n\n" + "\n".join(lines)

    class _FakeStore:
        def get_transcript(self, transcript_id: str) -> dict[str, Any]:
            return {
                "id": transcript_id,
                "slack_channel_id": "C123",
                "slack_channel_name": "bughunt",
                "message_count": 20_000,
                "created_at": "2026-07-27T09:00:00Z",
                "transcript_text": big_transcript,
            }

    monkeypatch.setattr(storage, "get_bughunt_store", lambda: _FakeStore())

    first = storage.get_bughunt_transcript("tx-big", chunk_index=0)

    assert first["chunk_count"] > 1
    assert first["chunk_index"] == 0
    assert first["is_truncated"] is True
    # The page itself must stay within the tool-result token cap.
    assert len(first["transcript_text"]) < len(big_transcript)

    last_index = first["chunk_count"] - 1
    last = storage.get_bughunt_transcript("tx-big", chunk_index=last_index)
    assert last["is_truncated"] is False

    # Out-of-range indices clamp to the last page instead of erroring.
    clamped = storage.get_bughunt_transcript("tx-big", chunk_index=999_999)
    assert clamped["chunk_index"] == last_index


def test_list_bughunt_tasks_reads_archived_tasks(monkeypatch) -> None:
    class _FakeStore:
        def list_tasks(
            self, channel_id: str, *, status: str | None = None
        ) -> list[dict[str, Any]]:
            assert channel_id == "C0000000050"
            assert status == "to_do"
            return [
                {
                    "id": "task-1",
                    "channel_id": channel_id,
                    "bug_name": "Crash on upload",
                    "bug_domain": "mobile",
                    "category": "functional",
                    "description": "App crashes.",
                    "status": "to_do",
                    "confidence": "high",
                    "priority": "P1",
                    "source": {"permalink": "https://example.slack.com/thread"},
                    "github_issue_url": "https://github.com/acme/repo/issues/1",
                }
            ]

    monkeypatch.setattr(storage, "get_bughunt_store", lambda: _FakeStore())

    result = storage.list_bughunt_tasks("C0000000050", status="to_do")

    assert result["task_count"] == 1
    assert result["tasks"][0]["task_id"] == "task-1"
    assert result["tasks"][0]["source_permalink"].startswith("https://")


def test_list_bughunt_tasks_requires_a_channel_when_none_resolvable(
    monkeypatch,
) -> None:
    monkeypatch.setattr(storage, "get_bughunt_store", lambda: None)

    with pytest.raises(ValueError, match="No channel specified"):
        storage.list_bughunt_tasks("")


def test_task_write_tools_are_not_exposed() -> None:
    assert not hasattr(storage, "persist_bughunt_tasks")
    assert not hasattr(storage, "create_bughunt_task")
    assert not hasattr(storage, "update_bughunt_task")
