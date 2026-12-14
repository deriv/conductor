"""Tests for browser tool parameter normalization."""

from __future__ import annotations

from src.browser.schema import BrowserToolSchema
from src.browser.utils import (
    looks_like_css_selector,
    looks_like_snapshot_ref,
    normalize_browser_tool_params,
)


def test_url_alias_maps_to_target_url() -> None:
    out = normalize_browser_tool_params(
        {"action": "open", "url": "https://your-app.com", "width": 430}
    )
    assert out["targetUrl"] == "https://your-app.com"  # nosec
    assert out["action"] == "open"  # nosec


def test_start_url_alias_maps_to_target_url() -> None:
    out = normalize_browser_tool_params(
        {"action": "open", "startUrl": "https://your-app.com", "width": 390}
    )
    assert out["targetUrl"] == "https://your-app.com"  # nosec


def test_click_action_rewrites_to_act_kind() -> None:
    out = normalize_browser_tool_params({"action": "click", "ref": "e12"})
    assert out["action"] == "act"  # nosec
    assert out["kind"] == "click"  # nosec
    assert out["ref"] == "e12"  # nosec


def test_existing_kind_not_overwritten() -> None:
    out = normalize_browser_tool_params(
        {"action": "click", "kind": "type", "text": "hi"}
    )
    assert out["action"] == "act"  # nosec
    assert out["kind"] == "type"  # nosec


def test_canonical_target_url_unchanged() -> None:
    out = normalize_browser_tool_params(
        {
            "action": "navigate",
            "targetUrl": "https://your-app.com/about",
            "url": "ignored",
        }
    )
    assert out["targetUrl"] == "https://your-app.com/about"  # nosec


def test_snapshot_ref_tokens() -> None:
    assert looks_like_snapshot_ref("e12")  # nosec
    assert looks_like_snapshot_ref("e5.f3")  # nosec
    assert not looks_like_snapshot_ref('button "Orders" [collapsed]')  # nosec
    assert not looks_like_snapshot_ref("#footer button")  # nosec


def test_css_ref_remapped_to_element() -> None:
    out = normalize_browser_tool_params(
        {
            "action": "click",
            "ref": "contentinfo button:has-text('Orders')",
        }
    )
    assert out["action"] == "act"  # nosec
    assert out["kind"] == "click"  # nosec
    assert out["element"] == "contentinfo button:has-text('Orders')"  # nosec
    assert "ref" not in out  # nosec


def test_aria_label_ref_not_treated_as_css() -> None:
    assert not looks_like_css_selector('button "Orders" [collapsed]')  # nosec
    out = normalize_browser_tool_params(
        {"action": "click", "ref": 'button "Orders" [collapsed]'}
    )
    assert out.get("ref") == 'button "Orders" [collapsed]'  # nosec
    assert "element" not in out  # nosec


def test_natural_language_is_not_a_css_selector() -> None:
    assert not looks_like_css_selector("Email field label/container")  # nosec


def test_live_action_aliases_use_canonical_browser_actions() -> None:
    assert normalize_browser_tool_params({"action": "list_tabs"})["action"] == "tabs"  # nosec
    assert (
        normalize_browser_tool_params({"action": "network_requests"})["action"]
        == "network"
    )  # nosec


def test_html_aliases_request_a_snapshot_with_the_right_mode() -> None:
    html = normalize_browser_tool_params({"action": "html_body"})
    assert html["action"] == "snapshot"  # nosec
    assert html["snapshotMode"] == "html_body"  # nosec

    content = normalize_browser_tool_params({"action": "content"})
    assert content["action"] == "snapshot"  # nosec
    assert content["snapshotMode"] == "parsed"  # nosec


def test_click_schemas_accept_selector() -> None:
    assert "selector" in BrowserToolSchema["properties"]  # nosec
    assert "selector" in BrowserToolSchema["properties"]["request"]["properties"]  # nosec
    assert "credentialKey" in BrowserToolSchema["properties"]["request"]["properties"]  # nosec


def test_click_schema_accepts_viewport_coordinates() -> None:
    click_properties = BrowserToolSchema["properties"]["request"]["properties"]
    assert click_properties["x"]["type"] == "number"  # nosec
    assert click_properties["y"]["type"] == "number"  # nosec
