"""In-page axe-core dump for ``browser_tool`` ``action=axe_scan``.

Pinned engine lives in ``src/browser/vendor/``. The agent must not paste
``axe.min.js`` into ``evaluate``. Native apps are out of scope (no HTML).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

AXE_VERSION = "4.10.3"
AXE_TAGS = ("wcag2a", "wcag2aa", "wcag22aa")
_VENDOR = Path(__file__).resolve().parent / "vendor"
_AXE_MIN = _VENDOR / "axe.min.js"
_AXE_RUN = _VENDOR / "axe-run.js"
_MAX_RULES_IN_SUMMARY = 40


def axe_source() -> str:
    """Return vendored ``axe.min.js`` (MPL-2.0)."""
    return _AXE_MIN.read_text(encoding="utf-8")


def inject_js() -> str:
    """Evaluate fn: load axe onto ``window`` and report whether ``axe.run`` exists."""
    return (
        "() => {\n"
        + axe_source()
        + "\nreturn typeof window.axe==='object' && typeof window.axe.run==='function';\n}"
    )


def run_js() -> str:
    """Evaluate fn: ``axe.run`` WCAG 2.2 AA tags; returns a Promise."""
    return _AXE_RUN.read_text(encoding="utf-8").strip()


def parse_evaluate_payload(raw: Any) -> dict[str, Any]:
    """Coerce an evaluate result into a dict."""
    if raw is None:
        return {"error": "axe_evaluate_empty"}
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return {"error": "axe_evaluate_empty"}
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            return {"error": "axe_evaluate_not_json", "preview": text[:200]}
        return (
            parsed if isinstance(parsed, dict) else {"error": "axe_evaluate_not_object"}
        )
    return {"error": "axe_evaluate_unexpected_type", "got": type(raw).__name__}


def compact_axe_result(payload: dict[str, Any]) -> dict[str, Any]:
    """Model-facing summary. Full dump stays on disk."""
    if payload.get("error"):
        return {
            "ok": False,
            "error": payload.get("error"),
            "message": payload.get("message"),
            "engine": AXE_VERSION,
        }
    violations = payload.get("violations") or []
    incomplete = payload.get("incomplete") or []
    if not isinstance(violations, list):
        violations = []
    if not isinstance(incomplete, list):
        incomplete = []

    def _rule_row(item: Any) -> dict[str, Any]:
        if not isinstance(item, dict):
            return {"id": "unknown", "nodes": 0}
        nodes = item.get("nodes") or []
        return {
            "id": item.get("id"),
            "impact": item.get("impact"),
            "help": item.get("help"),
            "nodes": len(nodes) if isinstance(nodes, list) else 0,
        }

    return {
        "ok": True,
        "engine": AXE_VERSION,
        "tags": list(AXE_TAGS),
        "url": payload.get("url"),
        "violation_count": len(violations),
        "incomplete_count": len(incomplete),
        "violations": [_rule_row(v) for v in violations[:_MAX_RULES_IN_SUMMARY]],
        "incomplete": [_rule_row(v) for v in incomplete[:_MAX_RULES_IN_SUMMARY]],
        "testEngine": payload.get("testEngine"),
    }
