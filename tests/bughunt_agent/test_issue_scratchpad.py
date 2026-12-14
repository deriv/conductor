"""Tests for bughunt file-backed extraction working memory."""

import json

import pytest


def _issue_dict(name: str, msg: str) -> dict:
    return {
        "bug_name": name,
        "bug_domain": "web",
        "category": "functional",
        "description": f"Description for {name}",
        "status": "in_progress",
        "confidence": "high",
        "priority": "P2",
        "labels": "chan",
        "source": {
            "timestamp": "2026-07-02T00:00:00Z",
            "sender": "@dave (<@U1>, dave@example.com)",
            "channel_id": "C1",
            "message_ts": msg,
        },
    }


class _FakeExecutorFS:
    """In-memory stand-in for the code-executor /files/* endpoints."""

    def __init__(self) -> None:
        self.files: dict[str, str] = {}

    def __call__(self, endpoint: str, payload: dict) -> dict:
        if endpoint == "mkdir":
            return {"success": True}
        if endpoint == "write":
            self.files[payload["path"]] = payload["content"]
            return {"success": True, "path": payload["path"]}
        if endpoint == "read":
            path = payload["path"]
            if path in self.files:
                return {"content": self.files[path]}
            return {"error": f"File not found: {path}"}
        return {"error": f"unsupported: {endpoint}"}


@pytest.fixture
def scratchpad_fs(monkeypatch):
    from bughunt_agent.tools import issue_scratchpad
    from src.tools import session_workspace_files

    fs = _FakeExecutorFS()
    # The scratchpad delegates file I/O to the shared workspace tools, so patch
    # the executor call + workspace resolution at that layer.
    monkeypatch.setattr(session_workspace_files, "call_executor_file_op", fs)
    monkeypatch.setattr(
        session_workspace_files,
        "current_session_workspace",
        lambda: "/workspace/exec/sess-1",
    )
    monkeypatch.setattr(
        session_workspace_files, "current_session_name", lambda: "sess-1"
    )
    # issue_scratchpad still checks current_session_workspace() for availability.
    monkeypatch.setattr(
        issue_scratchpad, "current_session_workspace", lambda: "/workspace/exec/sess-1"
    )
    return fs


def test_stage_and_load_round_trip(scratchpad_fs) -> None:
    from bughunt_agent.tools.issue_scratchpad import load_staged_issues, stage_issues

    issues = [_issue_dict("Bug A", "1.0"), _issue_dict("Bug B", "2.0")]
    result = stage_issues("tx-1", issues)

    assert result["staged"] is True
    assert result["issue_count"] == 2
    # JSON scratchpad written to the deterministic per-session path.
    assert (
        "/workspace/exec/sess-1/bughunt_issues/tx-1/issues.json" in scratchpad_fs.files
    )
    assert "/workspace/exec/sess-1/bughunt_issues/tx-1/issues.md" in scratchpad_fs.files

    loaded = load_staged_issues("tx-1")
    assert loaded.found is True
    assert loaded.count == 2
    assert {i["bug_name"] for i in loaded.issues} == {"Bug A", "Bug B"}


def test_restage_overwrites(scratchpad_fs) -> None:
    from bughunt_agent.tools.issue_scratchpad import load_staged_issues, stage_issues

    stage_issues("tx-1", [_issue_dict("Old", "1.0")])
    stage_issues("tx-1", [_issue_dict("New", "2.0")])

    loaded = load_staged_issues("tx-1")
    assert [i["bug_name"] for i in loaded.issues] == ["New"]


def test_load_missing_scratchpad_returns_not_found(scratchpad_fs) -> None:
    from bughunt_agent.tools.issue_scratchpad import load_staged_issues

    loaded = load_staged_issues("does-not-exist")
    assert loaded.found is False
    assert loaded.reason == "scratchpad_not_found"


def test_stage_without_workspace_reports_error(monkeypatch) -> None:
    from bughunt_agent.tools import issue_scratchpad

    monkeypatch.setattr(issue_scratchpad, "current_session_workspace", lambda: None)
    result = issue_scratchpad.stage_issues("tx-1", [_issue_dict("Bug", "1.0")])
    assert result["staged"] is False
    assert result["error"] == "no_session_workspace"


def test_read_bughunt_issues_paginates(monkeypatch, scratchpad_fs) -> None:
    from bughunt_agent.tools import storage
    from bughunt_agent.tools.issue_scratchpad import stage_issues

    stage_issues("tx-1", [_issue_dict(f"Bug {n}", f"{n}.0") for n in range(5)])

    page = storage.read_bughunt_issues("tx-1", offset=1, limit=2)
    assert page["total"] == 5
    assert page["offset"] == 1
    assert page["limit"] == 2
    assert [i["bug_name"] for i in page["issues"]] == ["Bug 1", "Bug 2"]


def test_read_bughunt_issues_missing_returns_not_staged(scratchpad_fs) -> None:
    from bughunt_agent.tools import storage

    result = storage.read_bughunt_issues("nope")
    assert result["status"] == "not_staged"
    assert result["total"] == 0


def test_scratchpad_json_payload_shape(scratchpad_fs) -> None:
    from bughunt_agent.tools.issue_scratchpad import stage_issues

    stage_issues("tx-1", [_issue_dict("Bug A", "1.0")])
    raw = scratchpad_fs.files["/workspace/exec/sess-1/bughunt_issues/tx-1/issues.json"]
    data = json.loads(raw)
    assert data["transcript_id"] == "tx-1"
    assert isinstance(data["issues"], list)
    assert data["issues"][0]["bug_name"] == "Bug A"


def test_partial_failure_marker_remains_inspectable(scratchpad_fs) -> None:
    from bughunt_agent.tools.issue_scratchpad import (
        load_staged_issues,
        stage_extraction_failure,
        stage_issues,
    )

    stage_issues("tx-1", [_issue_dict("Old stale bug", "1.0")])
    stage_extraction_failure(
        "tx-1",
        [{"chunk_index": 5, "error": "Invalid JSON"}],
        partial_issue_count=8,
    )

    loaded = load_staged_issues("tx-1")
    assert loaded.found is True
    assert loaded.partial is True
    assert loaded.failures[0]["chunk_index"] == 5


def test_progress_and_filing_metadata_round_trip(scratchpad_fs) -> None:
    from bughunt_agent.tools.issue_scratchpad import load_staged_issues, stage_issues

    issue = _issue_dict("Bug A", "1.0")
    issue.update({"gh_issue_number": 42, "filing_status": "filed"})
    progress = {
        "chunks_total": 3,
        "chunks_processed": 1,
        "bugs_found": 1,
        "bugs_filed": 1,
        "skipped_duplicates": 0,
        "flagged_related": 0,
        "chunks_failed": [],
    }
    stage_issues("tx-1", [issue], progress=progress)

    loaded = load_staged_issues("tx-1")
    assert loaded.progress == progress
    assert loaded.issues[0]["gh_issue_number"] == 42
    markdown = scratchpad_fs.files[
        "/workspace/exec/sess-1/bughunt_issues/tx-1/issues.md"
    ]
    assert "chunks: 1/3" in markdown
    assert "GitHub: #42" in markdown
