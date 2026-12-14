"""Tests for viewport reminder on browser_tool open/start without dimensions."""

from src.browser.browser_tool import _with_viewport_reminder


def test_reminder_when_viewport_missing() -> None:
    out = _with_viewport_reminder({"targetId": "t1"}, width=None, height=None)
    assert "viewport_reminder" in out
    assert "width=430" in out["viewport_reminder"]
    assert out["targetId"] == "t1"


def test_reminder_when_only_one_dimension() -> None:
    out = _with_viewport_reminder({"ok": True}, width=430, height=None)
    assert "viewport_reminder" in out


def test_no_reminder_when_both_dimensions() -> None:
    out = _with_viewport_reminder({"targetId": "t1"}, width=430, height=932)
    assert out == {"targetId": "t1"}
