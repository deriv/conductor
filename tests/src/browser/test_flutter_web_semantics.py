"""Flutter web: enable a11y on snapshot, read aria-label from flt-semantics."""

from __future__ import annotations

from typing import Any

import pytest

from src.browser import browser_tool as bt
from src.dom_parser.utils import extract_page_tree

_FLUTTER_HTML = """
<html><body>
  <flt-glass-pane>
    <canvas></canvas>
    <flt-semantics-host>
      <flt-semantics role="button" aria-label="Log in" data-adk-id="e1"></flt-semantics>
      <flt-semantics role="textbox" aria-label="Email"
        aria-valuetext="qa@example.com" data-adk-id="e2"></flt-semantics>
      <flt-semantics data-adk-id="e3"></flt-semantics>
    </flt-semantics-host>
  </flt-glass-pane>
</body></html>
"""


def test_js_result_is_true_rejects_html_blobs() -> None:
    assert bt._js_result_is_true(True) is True
    assert bt._js_result_is_true("true") is True
    assert bt._js_result_is_true({"html": "<p>x</p>"}) is False
    assert bt._js_result_is_true(False) is False
    assert bt._js_result_is_true(None) is False


def test_enable_a11y_js_clicks_semantics_placeholder_first() -> None:
    assert "flt-semantics-placeholder" in bt._ENABLE_FLUTTER_A11Y_JS
    placeholder_at = bt._ENABLE_FLUTTER_A11Y_JS.index("flt-semantics-placeholder")
    fallback_at = bt._ENABLE_FLUTTER_A11Y_JS.index("Enable accessibility")
    assert placeholder_at < fallback_at


def test_parsed_tree_reads_flutter_aria_label_and_valuetext() -> None:
    tree = extract_page_tree(_FLUTTER_HTML)
    assert 'button "Log in" [ref=e1]' in tree
    assert 'textbox "Email"' in tree
    assert 'value="qa@example.com"' in tree
    # Unlabelled chrome nodes are not dumped.
    assert "flt-semantics" not in tree
    assert "flt-glass-pane" not in tree


def test_aria_label_names_only_elements_without_visible_text() -> None:
    """The ARIA name is a fallback, never an override.

    Flutter semantics nodes and icon-only controls have no text, so they need
    aria-label. Standard elements keep their visible copy — a lazy label like
    aria-label="button" must not hide "Place order" from the agent.
    """
    icon_only = (
        '<html><body><button aria-label="Close dialog" data-adk-id="e1">'
        "<svg><path/></svg></button></body></html>"
    )
    assert 'button "Close dialog" [ref=e1]' in extract_page_tree(icon_only)

    lazy_label = (
        '<html><body><button aria-label="button" data-adk-id="e1">'
        "Place order</button></body></html>"
    )
    assert 'button "Place order" [ref=e1]' in extract_page_tree(lazy_label)

    labelled_link = (
        '<html><body><a href="/p" aria-label="Go to plans page" data-adk-id="e1">'
        "Plans</a></body></html>"
    )
    assert 'link "Plans" [ref=e1]' in extract_page_tree(labelled_link)


def test_aria_valuetext_is_a_value_not_a_name() -> None:
    html = (
        '<html><body><div role="progressbar" aria-valuetext="Step 2 of 5"'
        ' data-adk-id="e1"></div></body></html>'
    )
    tree = extract_page_tree(html)
    assert 'progressbar [ref=e1] [value="Step 2 of 5"]' in tree
    # Not duplicated as the node name.
    assert 'progressbar "Step 2 of 5"' not in tree


@pytest.mark.parametrize("detected", [True, "true"])
def test_inject_enables_flutter_a11y_before_refs(
    monkeypatch: pytest.MonkeyPatch, detected: bool | str
) -> None:
    calls: list[str] = []
    slept: list[float] = []

    class FakeClient:
        def act(self, request: dict[str, Any], _profile: str | None = None) -> Any:
            fn = request.get("fn") or ""
            if fn == bt._IS_FLUTTER_WEB_JS:
                calls.append("detect")
                return {"result": detected}
            if fn == bt._ENABLE_FLUTTER_A11Y_JS:
                calls.append("enable")
                return {"result": True}
            calls.append("html")
            return {
                "result": {
                    "html": _FLUTTER_HTML,
                    "url": "https://example.com",
                    "title": "App",
                }
            }

        def snapshot(self, **_kwargs: Any) -> Any:
            calls.append("refs")
            return {"ok": True, "refsInjected": True, "frames": []}

    def fake_sleep(delay: float) -> None:
        slept.append(delay)

    monkeypatch.setattr(bt.time, "sleep", fake_sleep)

    (bt._inject_refs_and_get_html({}, FakeClient(), None, "qa"))

    assert calls == ["detect", "enable", "refs", "html"]
    assert slept == [bt._FLUTTER_A11Y_ENABLE_DELAY_S]


def test_inject_skips_enable_on_non_flutter_pages() -> None:
    calls: list[str] = []

    class FakeClient:
        def act(self, request: dict[str, Any], _profile: str | None = None) -> Any:
            fn = request.get("fn") or ""
            if fn == bt._IS_FLUTTER_WEB_JS:
                calls.append("detect")
                return {"result": False}
            if fn == bt._ENABLE_FLUTTER_A11Y_JS:
                calls.append("enable")
                return {"result": True}
            calls.append("html")
            return {
                "result": {
                    "html": "<html><body>Ready</body></html>",
                    "url": "https://example.com",
                    "title": "Example",
                }
            }

        def snapshot(self, **_kwargs: Any) -> Any:
            calls.append("refs")
            return {"ok": True, "refsInjected": True, "frames": []}

    (bt._inject_refs_and_get_html({}, FakeClient(), None, "qa"))

    assert calls == ["detect", "refs", "html"]
    assert "enable" not in calls
