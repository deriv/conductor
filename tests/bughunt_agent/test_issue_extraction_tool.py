"""Tests for chunked extraction with inline GitHub filing."""

from __future__ import annotations

from dataclasses import dataclass, field

import pytest

from bughunt_agent.tools.gh_filing import ExistingIssueIndex
from bughunt_agent.tools.transcript_chunker import (
    ChunkResult,
    TranscriptIndex,
    TranscriptUnit,
)


def _issue(name: str, message_ts: str, *, status: str = "to_do") -> dict:
    return {
        "bug_name": name,
        "bug_domain": "web",
        "category": "functional",
        "description": f"Description for {name}",
        "status": status,
        "confidence": "high",
        "priority": "P2",
        "labels": "bugs",
        "source": {
            "timestamp": "2026-07-23T00:00:00Z",
            "sender": "@qa (<@U1>, qa@example.com)",
            "permalink": f"https://example.slack.com/archives/C1/p{message_ts}",
            "channel_id": "C1",
            "message_ts": message_ts,
            "thread_ts": message_ts,
        },
    }


class _FakeStore:
    def get_transcript(self, transcript_id: str) -> dict:
        return {
            "id": transcript_id,
            "slack_channel_id": "C1",
            "slack_channel_name": "bugs",
            "transcript_text": "stored transcript",
        }


@dataclass
class _FakeContext:
    state: dict = field(default_factory=dict)


class _Extractor:
    def __init__(self, responses: dict[str, object]) -> None:
        self.responses = responses

    async def run_async(self, *, args: dict, tool_context: object):
        request = args["request"]
        response = self.responses[request]
        if isinstance(response, BaseException):
            raise response
        return response


def _chunk_result() -> ChunkResult:
    index = TranscriptIndex(
        message_lines={"1.0": "bug one", "2.0": "bug two"},
        message_to_thread={"1.0": "1.0", "2.0": "2.0"},
    )
    return ChunkResult(
        chunks=["chunk-one", "chunk-two"],
        index=index,
        units=[
            TranscriptUnit("bug one", "1.0", "1.0", 10),
            TranscriptUnit("bug two", "2.0", "2.0", 10),
        ],
    )


@pytest.fixture
def extraction_env(monkeypatch):
    from bughunt_agent.tools import issue_extraction

    staged: dict = {}
    monkeypatch.setattr(issue_extraction, "get_bughunt_store", lambda: _FakeStore())
    monkeypatch.setattr(
        issue_extraction, "chunk_transcript", lambda *a, **k: _chunk_result()
    )
    monkeypatch.setattr(
        issue_extraction,
        "load_existing_issues",
        lambda repo: ExistingIssueIndex(),
    )

    def stage(transcript_id, issues, **kwargs):
        staged.update(
            {
                "transcript_id": transcript_id,
                "issues": [dict(issue) for issue in issues],
                **kwargs,
            }
        )
        return {"staged": True, "issue_count": len(issues)}

    monkeypatch.setattr(issue_extraction, "stage_issues", stage)
    return issue_extraction, staged


@pytest.mark.asyncio
async def test_successful_chunks_file_inline_and_return_compact_progress(
    monkeypatch, extraction_env
) -> None:
    issue_extraction, staged = extraction_env
    extractor = _Extractor(
        {
            "chunk-one": [_issue("Bug one", "1.0")],
            "chunk-two": [_issue("Bug two", "2.0", status="released")],
        }
    )
    monkeypatch.setattr(
        issue_extraction, "_issue_extractor_tool", lambda multiplier=1.0: extractor
    )
    filed: list[str] = []

    def file_issue(issue, channel_name, repo, related):
        filed.append(issue.bug_name)
        number = len(filed)
        return {
            "filed": True,
            "issue_number": number,
            "html_url": f"https://github.com/org/repo/issues/{number}",
        }

    monkeypatch.setattr(issue_extraction, "file_bug_to_github", file_issue)

    result = issue_extraction.extract_bughunt_issues("tx-1", _FakeContext())

    assert filed == ["Bug one", "Bug two"]
    assert result["filed_count"] == 2
    assert result["issue_count"] == 2
    assert result["partial"] is False
    assert result["gh_issue_numbers"] == [1, 2]
    assert staged["progress"]["chunks_processed"] == 2
    assert staged["issues"][1]["status"] == "released"
    assert set(result["preview"][0]) == {
        "bug_name",
        "priority",
        "status",
        "message_ts",
        "gh_issue_number",
    }


@pytest.mark.asyncio
async def test_chunk_failure_does_not_block_successful_chunk(
    monkeypatch, extraction_env
) -> None:
    issue_extraction, staged = extraction_env
    extractor = _Extractor(
        {
            "chunk-one": [_issue("Bug one", "1.0")],
            "chunk-two": RuntimeError("extractor unavailable"),
        }
    )
    monkeypatch.setattr(
        issue_extraction, "_issue_extractor_tool", lambda multiplier=1.0: extractor
    )
    monkeypatch.setattr(
        issue_extraction,
        "file_bug_to_github",
        lambda *args: {
            "filed": True,
            "issue_number": 10,
            "html_url": "https://github.com/org/repo/issues/10",
        },
    )
    monkeypatch.setattr(issue_extraction.settings, "BUGHUNT_EXTRACT_CHUNK_RETRIES", 0)

    result = issue_extraction.extract_bughunt_issues("tx-1", _FakeContext())

    assert result["filed_count"] == 1
    assert result["partial"] is True
    assert result["chunk_failures"][0]["chunk_index"] == 2
    assert staged["issues"][0]["bug_name"] == "Bug one"
    assert staged["partial"] is True


@pytest.mark.asyncio
async def test_invalid_source_message_ts_is_dropped(
    monkeypatch, extraction_env
) -> None:
    issue_extraction, staged = extraction_env
    extractor = _Extractor(
        {
            "chunk-one": [_issue("Fabricated", "999.0")],
            "chunk-two": [],
        }
    )
    monkeypatch.setattr(
        issue_extraction, "_issue_extractor_tool", lambda multiplier=1.0: extractor
    )
    called = {"file": False}

    def file_issue(*args):
        called["file"] = True
        return {"filed": True}

    monkeypatch.setattr(issue_extraction, "file_bug_to_github", file_issue)

    result = issue_extraction.extract_bughunt_issues("tx-1", _FakeContext())

    assert called["file"] is False
    assert result["filed_count"] == 0
    assert (
        result["validation_errors"][0]["error"] == "source.message_ts_not_in_transcript"
    )
    assert staged["issues"] == []


@pytest.mark.asyncio
async def test_finish_reason_truncation_retries_with_higher_budget(monkeypatch) -> None:
    from bughunt_agent.agents.issue_extraction_agent import FINISH_REASON_STATE_KEY
    from bughunt_agent.tools import issue_extraction

    class Truncated:
        async def run_async(self, *, args, tool_context):
            tool_context.state[FINISH_REASON_STATE_KEY] = "MAX_TOKENS"
            return []

    class Boosted:
        async def run_async(self, *, args, tool_context):
            tool_context.state[FINISH_REASON_STATE_KEY] = "STOP"
            return [_issue("Recovered", "1.0")]

    monkeypatch.setattr(
        issue_extraction,
        "_issue_extractor_tool",
        lambda multiplier=1.0: Boosted() if multiplier == 1.5 else Truncated(),
    )

    issues, failure, recovered = issue_extraction._extract_request_with_retries(
        tool=Truncated(),
        request="chunk",
        tool_context=_FakeContext(),
        chunk_index=1,
    )

    assert failure is None
    assert issues[0]["bug_name"] == "Recovered"
    assert recovered[0]["recovery"] == "higher_output_budget"


def test_clear_finish_reason_tolerates_state_without_delitem() -> None:
    """ADK state may lack __delitem__; clearing must not raise AttributeError."""
    from bughunt_agent.agents.issue_extraction_agent import FINISH_REASON_STATE_KEY
    from bughunt_agent.tools import issue_extraction

    class _NoDeleteState:
        def __init__(self) -> None:
            self._data = {FINISH_REASON_STATE_KEY: "MAX_TOKENS"}

        def __getitem__(self, key):
            return self._data[key]

        def __setitem__(self, key, value) -> None:
            self._data[key] = value

        def get(self, key, default=None):
            return self._data.get(key, default)

        def pop(self, key, default=None):
            return self._data.pop(key, default)

    @dataclass
    class _Ctx:
        state: _NoDeleteState = field(default_factory=_NoDeleteState)

    ctx = _Ctx()
    assert FINISH_REASON_STATE_KEY in ctx.state._data

    issue_extraction._clear_finish_reason(ctx)  # type: ignore[arg-type]

    assert FINISH_REASON_STATE_KEY not in ctx.state._data


def test_clear_finish_reason_tolerates_state_without_pop_or_delitem() -> None:
    """If neither pop nor del is available, clear is a silent no-op."""
    from bughunt_agent.agents.issue_extraction_agent import FINISH_REASON_STATE_KEY
    from bughunt_agent.tools import issue_extraction

    class _GetSetOnlyState:
        def __init__(self) -> None:
            self._data = {FINISH_REASON_STATE_KEY: "STOP"}

        def __getitem__(self, key):
            return self._data[key]

        def __setitem__(self, key, value) -> None:
            self._data[key] = value

        def get(self, key, default=None):
            return self._data.get(key, default)

    @dataclass
    class _Ctx:
        state: _GetSetOnlyState = field(default_factory=_GetSetOnlyState)

    ctx = _Ctx()
    issue_extraction._clear_finish_reason(ctx)  # type: ignore[arg-type]
    # Key remains because delete is unsupported; must not raise.
    assert ctx.state.get(FINISH_REASON_STATE_KEY) == "STOP"


@pytest.mark.asyncio
async def test_twice_truncated_chunk_is_split_in_half(monkeypatch) -> None:
    from bughunt_agent.tools import issue_extraction

    chunk = (
        "Channel: #bugs (C1)\n\n"
        "2026-07-23T00:00:00Z [msg:1.0] [thread:1.0] @qa: bug one\n\n"
        "2026-07-23T00:01:00Z [msg:2.0] [thread:2.0] @qa: bug two"
    )

    def extract(**kwargs):
        request = kwargs["request"]
        if "bug one" in request and "bug two" in request:
            return [], {"chunk_index": 1, "error": "truncated", "truncated": True}, []
        message_ts = "1.0" if "bug one" in request else "2.0"
        return [_issue(f"Bug {message_ts}", message_ts)], None, []

    monkeypatch.setattr(issue_extraction, "_extract_request_with_retries", extract)
    monkeypatch.setattr(
        issue_extraction, "_issue_extractor_tool", lambda multiplier=1.0: object()
    )

    (
        issues,
        failures,
        recovered,
    ) = issue_extraction._extract_truncated_chunk_by_halves(
        chunk=chunk,
        tool_context=_FakeContext(),
        chunk_index=1,
        channel_header="Channel: #bugs (C1)",
    )

    assert not failures
    assert len(issues) == 2
    assert recovered[0]["recovery"] == "split_chunk_in_half"
