"""Compact live-thinking snapshot for Builder CI jobs.

Slack's PlanBuilder already classifies thought / tool / intermediary text.
This is the same trail, sized for a dashboard card and a cheap JSONB write.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

PROGRESS_DEBOUNCE_S = 1.5
_MAX_CURRENT_CHARS = 1500
_MAX_STEPS = 8
_MAX_TITLE = 80
_KINDS = frozenset({"thinking", "tool", "step"})


def _clip(text: str, limit: int) -> str:
    stripped = text.strip()
    if len(stripped) <= limit:
        return stripped
    return stripped[: limit - 1] + "…"


def _title(text: str) -> str:
    first = text.strip().splitlines()[0].strip() if text.strip() else ""
    return _clip(first, _MAX_TITLE)


class JobProgress:
    """Accumulate one job's current thought/tool trail."""

    def __init__(self) -> None:
        self.kind = "thinking"
        self.current = ""
        self.steps: list[dict[str, str]] = []
        self._dirty = False
        self._last_write = 0.0

    @classmethod
    def from_snapshot(cls, raw: object) -> JobProgress:
        inst = cls()
        if not isinstance(raw, dict):
            return inst
        kind = raw.get("kind")
        if kind in _KINDS:
            inst.kind = str(kind)
        current = raw.get("current")
        if isinstance(current, str):
            inst.current = _clip(current, _MAX_CURRENT_CHARS)
        steps = raw.get("steps")
        if isinstance(steps, list):
            for step in steps[-_MAX_STEPS:]:
                if not isinstance(step, dict):
                    continue
                title = str(step.get("title") or "").strip()
                skind = step.get("kind")
                if title and skind in _KINDS:
                    inst.steps.append(
                        {"kind": str(skind), "title": _clip(title, _MAX_TITLE)}
                    )
        return inst

    def add_thinking(self, text: str) -> None:
        clipped = text.strip()
        if not clipped:
            return
        if self.kind != "thinking":
            self.current = ""
        self.kind = "thinking"
        combined = f"{self.current}{clipped}" if self.current else clipped
        self.current = _clip(combined, _MAX_CURRENT_CHARS)
        self._dirty = True

    def add_tool(self, name: str) -> None:
        self._flush_thinking_step()
        title = _clip(name.replace("_", " "), _MAX_TITLE) or "tool"
        self.kind = "tool"
        self.current = title
        self._append_step("tool", title)
        self._dirty = True

    def add_step(self, text: str) -> None:
        title = _title(text)
        if not title:
            return
        self._flush_thinking_step()
        self.kind = "step"
        self.current = _clip(text, _MAX_CURRENT_CHARS)
        self._append_step("step", title)
        self._dirty = True

    def snapshot(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "current": self.current,
            "steps": list(self.steps),
            "updated_at": datetime.now(UTC).isoformat(),
        }

    def take_if_due(self, now: float, *, force: bool = False) -> dict[str, Any] | None:
        if not self._dirty:
            return None
        if (
            not force
            and self._last_write
            and now - self._last_write < PROGRESS_DEBOUNCE_S
        ):
            return None
        self._dirty = False
        self._last_write = now
        return self.snapshot()

    def _flush_thinking_step(self) -> None:
        if self.kind == "thinking" and self.current:
            self._append_step("thinking", _title(self.current))

    def _append_step(self, kind: str, title: str) -> None:
        title = _clip(title, _MAX_TITLE)
        if not title:
            return
        if self.steps and self.steps[-1].get("title") == title:
            return
        self.steps.append({"kind": kind, "title": title})
        if len(self.steps) > _MAX_STEPS:
            self.steps = self.steps[-_MAX_STEPS:]


def ingest_event(progress: JobProgress, event: object) -> None:
    """Classify one ADK event into thinking / tool / step."""
    is_final = getattr(event, "is_final_response", None)
    if callable(is_final) and is_final():
        return
    content = getattr(event, "content", None)
    role = getattr(content, "role", None) if content is not None else None
    if role and role != "model":
        return
    parts = getattr(content, "parts", None) if content is not None else None
    if not parts:
        return
    for part in parts:
        function_call = getattr(part, "function_call", None)
        if function_call:
            name = getattr(function_call, "name", None) or "tool"
            progress.add_tool(str(name))
            continue
        text = getattr(part, "text", None)
        if not text or not str(text).strip():
            continue
        if getattr(part, "thought", False):
            progress.add_thinking(str(text))
        else:
            progress.add_step(str(text))
