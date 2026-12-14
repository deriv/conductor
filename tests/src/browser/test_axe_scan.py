"""Pinned axe-core dump helper (no live browser)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from src.browser import axe_scan
from src.browser import browser_tool as bt
from src.browser.constants import BROWSER_TOOL_ACTIONS


def test_axe_version_and_tags_are_pinned() -> None:
    assert axe_scan.AXE_VERSION == "4.10.3"
    assert "wcag22aa" in axe_scan.AXE_TAGS
    source = axe_scan.axe_source()
    assert "axe v4.10.3" in source[:80]
    assert "Deque" in source[:200]


def test_inject_and_run_js_are_self_contained() -> None:
    inject = axe_scan.inject_js()
    run = axe_scan.run_js()
    assert inject.startswith("() => {")
    assert "window.axe.run" in inject
    assert "wcag22aa" in run
    assert "@axe-core/playwright" not in run
    assert "AxeBuilder" not in run


def test_compact_axe_result_counts_violations() -> None:
    summary = axe_scan.compact_axe_result(
        {
            "url": "https://example.com/login",
            "violations": [
                {
                    "id": "button-name",
                    "impact": "critical",
                    "help": "Buttons must have discernible text",
                    "nodes": [{}, {}],
                }
            ],
            "incomplete": [{"id": "color-contrast", "nodes": [{}]}],
        }
    )
    assert summary["ok"] is True
    assert summary["violation_count"] == 1
    assert summary["incomplete_count"] == 1
    assert summary["violations"][0]["id"] == "button-name"
    assert summary["violations"][0]["nodes"] == 2
    assert summary["engine"] == "4.10.3"


def test_compact_axe_result_preserves_errors() -> None:
    summary = axe_scan.compact_axe_result({"error": "axe_not_loaded"})
    assert summary["ok"] is False
    assert summary["error"] == "axe_not_loaded"


def test_parse_evaluate_payload_json_string() -> None:
    payload = axe_scan.parse_evaluate_payload('{"violations":[]}')
    assert payload == {"violations": []}
    assert axe_scan.parse_evaluate_payload(None)["error"] == "axe_evaluate_empty"


def test_axe_scan_is_a_browser_tool_action() -> None:
    assert "axe_scan" in BROWSER_TOOL_ACTIONS


def test_axe_scan_action_writes_dump_and_summary(tmp_path: Path, monkeypatch) -> None:
    calls: list[str] = []

    def fake_eval(js: str, **_kwargs: Any) -> Any:
        calls.append("inject" if len(js) > 10_000 else js[:200])
        if js.startswith("() => typeof window.axe"):
            return False
        if "return typeof window.axe==='object'" in js:
            return True
        if "wcag22aa" in js:
            return {
                "url": "https://example.com/",
                "violations": [
                    {
                        "id": "image-alt",
                        "impact": "critical",
                        "help": "Images must have alternate text",
                        "nodes": [{"target": ["img"]}],
                    }
                ],
                "incomplete": [],
            }
        return None

    monkeypatch.setattr(bt, "_evaluate_in_browser", fake_eval)
    save_path = f"/tmp/{tmp_path.name}-axe.json"  # nosec B108

    result = bt._axe_scan_current_page(
        params={"savePath": save_path},
        client=None,
        proxy_request_fn=None,
        profile=None,
    )
    text = json.loads(result["content"][0]["text"])
    assert text["ok"] is True
    assert text["violation_count"] == 1
    assert text["violations"][0]["id"] == "image-alt"
    dumped = json.loads(Path(save_path).read_text(encoding="utf-8"))
    assert dumped["violations"][0]["id"] == "image-alt"
    assert "inject" in calls
    assert any("axe_not_loaded" in c for c in calls)


def test_normalize_evaluate_fn_unwraps_uninvoked_iife() -> None:
    inner = bt._normalize_evaluate_fn("(() => {\n  return {ok: true};\n})")
    assert inner.startswith("() =>")
    assert "return {ok: true}" in inner
    already = "(() => ({a: 1}))()"
    assert bt._normalize_evaluate_fn(already) == already
    stmt = "return document.title"
    assert bt._normalize_evaluate_fn(stmt) == stmt


def test_axe_scan_prefers_server_act_kind(tmp_path: Path) -> None:
    save_path = f"/tmp/{tmp_path.name}-axe-act.json"  # nosec B108

    class _Client:
        def act(self, body: dict, _profile: str | None = None) -> dict:
            assert body["kind"] == "axe_scan"
            return {
                "ok": True,
                "result": {
                    "url": "https://example.com/",
                    "violations": [],
                    "incomplete": [],
                },
            }

    result = bt._axe_scan_current_page(
        params={"savePath": save_path},
        client=_Client(),
        proxy_request_fn=None,
        profile=None,
    )
    text = json.loads(result["content"][0]["text"])
    assert text["ok"] is True
    assert text["violation_count"] == 0
    dumped = json.loads(Path(save_path).read_text(encoding="utf-8"))
    assert dumped["violations"] == []
