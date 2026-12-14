"""Tests for deterministic discovery tool-result compaction."""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest

from discovery_agent.callbacks.error_handling import (
    _compact_bulky_tool_result,
    _prepare_bulky_browser_capture,
)


def test_raw_html_snapshot_is_persisted_instead_of_returned_inline() -> None:
    context = MagicMock()
    context.invocation_id = "verify/run:42"
    context.state = {}
    args = {
        "args": {
            "action": "snapshot",
            "snapshotMode": "html_full",
            "targetId": "tab-1",
        }
    }

    _prepare_bulky_browser_capture("browser_tool", args, context)

    path = args["args"]["savePath"]
    assert path.startswith("/tmp/discovery-verify-run-42-1-")
    assert path.endswith("-html_full.html")
    assert ".." not in path


def test_network_compaction_prioritizes_http_failures() -> None:
    requests = [
        {
            "url": f"https://example.com/assets/{index}/" + ("x" * 2_000),
            "method": "GET",
            "status": 200,
        }
        for index in range(25)
    ]
    requests.append(
        {
            "url": "https://example.com/api/checkout",
            "method": "POST",
            "status": 500,
            "error": "Internal Server Error",
        }
    )
    result = {"content": [{"type": "text", "text": json.dumps({"requests": requests})}]}

    compacted = _compact_bulky_tool_result(
        "browser_tool", {"action": "network"}, result
    )
    payload = json.loads(compacted["content"][0]["text"])

    assert payload["compacted"] is True
    assert payload["total_items"] == 26
    assert len(payload["items"]) == 21
    assert payload["items"][0]["status"] == 500
    assert payload["items"][0]["url"].endswith("/api/checkout")


def test_playwright_compaction_keeps_failure_and_verbatim_tail() -> None:
    result = (
        "start\n"
        + ("normal output\n" * 2_000)
        + "Error: expected visible, received hidden at checkout.spec.ts:44\n"
        + ("more output\n" * 2_000)
        + "FINAL FAILURE SUMMARY"
    )

    compacted = _compact_bulky_tool_result("run_playwright_script", {}, result)

    assert len(compacted) < len(result)
    assert "checkout.spec.ts:44" in compacted
    assert compacted.endswith("FINAL FAILURE SUMMARY")


@pytest.mark.asyncio
async def test_full_result_survives_compaction_with_all_failures_and_fields(
    monkeypatch, tmp_path
):
    from discovery_agent.callbacks import error_handling as errors

    rows = [
        {
            "status": 500,
            "url": f"https://example.com/api/{i}",
            "responseBody": "important evidence" * 200,
        }
        for i in range(30)
    ]
    result = {"content": [{"type": "text", "text": json.dumps({"requests": rows})}]}
    path = tmp_path / "evidence.txt"

    def persist(text):
        path.write_text(text)
        return {"path": str(path), "sha256": "hash", "chars": len(text)}

    monkeypatch.setattr(errors, "save_result_artifact", persist)
    compacted = await errors._persist_and_compact_tool_result(
        "browser_tool", {"action": "network"}, result
    )
    assert compacted["full_result"]["path"] == str(path)
    assert json.loads(path.read_text()) == result
    payload = json.loads(compacted["preview"]["content"][0]["text"])
    assert payload["failure_items"] == 30
    assert len(payload["items"]) == 30


@pytest.mark.asyncio
async def test_persistence_failure_keeps_the_original_result(monkeypatch):
    from discovery_agent.callbacks import error_handling as errors

    result = "prefix" * 10000 + "critical final evidence"

    def fail(_text):
        raise OSError("disk full")

    monkeypatch.setattr(errors, "save_result_artifact", fail)
    assert (
        await errors._persist_and_compact_tool_result(
            "run_playwright_script", {}, result
        )
        == result
    )
