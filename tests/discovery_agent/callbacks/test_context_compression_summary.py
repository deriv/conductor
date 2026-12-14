"""Tests for context-compression summary serialization."""

from __future__ import annotations

import asyncio
import json
from copy import deepcopy
from types import SimpleNamespace

from google.adk.models.llm_request import LlmRequest
from google.genai import types

from discovery_agent.callbacks.context_compression import (
    _serialize_summary,
    _summarise_function_call,
)


def test_deduplication_never_persists_pointers_into_summary(monkeypatch):
    from discovery_agent.callbacks import context_compression as compression

    body = "SHALL preserve the full requirement.\n" * 1000
    contents = [
        types.Content(role="user", parts=[types.Part(text="Review requirements")])
    ]
    for call_id in ("first", "second"):
        contents.extend(
            [
                types.Content(
                    role="model",
                    parts=[
                        types.Part(
                            function_call=types.FunctionCall(
                                id=call_id,
                                name="read_text_file",
                                args={"file_path": "/tmp/spec.md"},
                            )
                        )
                    ],
                ),
                types.Content(
                    role="user",
                    parts=[
                        types.Part(
                            function_response=types.FunctionResponse(
                                id=call_id,
                                name="read_text_file",
                                response={"path": "/tmp/spec.md", "content": body},
                            )
                        )
                    ],
                ),
            ]
        )
    request = LlmRequest(
        contents=contents,
        config=types.GenerateContentConfig(system_instruction="Review"),
    )
    context = SimpleNamespace(
        agent_name="web_quality_automation_engineer",
        state={"_ctx_reinject_file_cache": False},
    )
    monkeypatch.setattr(compression, "resolve_effective_limit", lambda *_: 100)
    monkeypatch.setattr(compression, "resolve_hard_input_ceiling", lambda *_: 100000)

    async def _noop_pin(*_args, **_kwargs):
        return None

    monkeypatch.setattr(compression, "_ensure_pinned_goal_async", _noop_pin)

    async def summarize(incoming, *_args, **_kwargs):
        assert "duplicate_of_later_response" not in str(incoming)
        return deepcopy(incoming)

    monkeypatch.setattr(compression, "_summarize_conversation_with_llm", summarize)
    monkeypatch.setattr(
        compression,
        "_enforce_post_summarization_budget",
        lambda incoming, *_args, **_kwargs: (incoming, False),
    )
    asyncio.run(compression.handle_context_length(context, request))
    assert "duplicate_of_later_response" not in json.dumps(
        context.state[compression._SUMMARY_STATE_KEY]
    )
    assert "duplicate_of_later_response" in str(request.contents)


def test_serialize_summary_omits_inline_image_bytes() -> None:
    contents = [
        types.Content(
            role="user",
            parts=[
                types.Part(text="see screenshot"),
                types.Part(
                    inline_data=types.Blob(
                        mime_type="image/jpeg",
                        data=b"\xff\xd8\xff" + b"\x00" * 100,
                    )
                ),
            ],
        )
    ]

    serialized = _serialize_summary(contents)

    # Must be json.dumps-able (sqlite session service requires this).
    json.dumps(serialized)

    parts = serialized[0]["parts"]
    assert parts[0] == {"text": "see screenshot"}  # nosec
    assert "inline_data" not in parts[1]  # nosec
    assert "omitted inline image" in parts[1]["text"]  # nosec
    assert "image/jpeg" in parts[1]["text"]  # nosec


def test_serialize_summary_preserves_function_response() -> None:
    contents = [
        types.Content(
            role="user",
            parts=[
                types.Part(
                    function_response=types.FunctionResponse(
                        name="browser_tool",
                        response={"ok": True},
                    )
                )
            ],
        )
    ]

    serialized = _serialize_summary(contents)
    json.dumps(serialized)
    fr = serialized[0]["parts"][0]["function_response"]
    assert fr["name"] == "browser_tool"  # nosec
    assert fr["response"] == {"ok": True}  # nosec


def test_summarise_function_call_tolerates_non_string_args() -> None:
    """LLM-supplied tool args aren't guaranteed to be strings; a non-empty int
    (e.g. an issue number passed as `search`) previously raised
    `TypeError: 'int' object is not subscriptable` when sliced with `[:100]`.
    """
    fc = types.FunctionCall(
        name="list_github_issues",
        args={"owner": "acme", "repo": "widgets", "search": 123, "state": "open"},
    )

    summary = _summarise_function_call(fc)

    assert "search='123'" in summary  # nosec
