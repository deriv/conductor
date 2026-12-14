"""Guard against `navigate` targets the model typed/invented instead of clicking.

See `_require_known_nav_target` in `src/browser/browser_tool.py`.
"""

from __future__ import annotations

import pytest

from src.browser import browser_tool as bt
from src.config.settings import settings


@pytest.fixture(autouse=True)
def _isolated_invocation():
    """Every test gets a fresh invocation_id so allowlists never leak between tests."""
    invocation_id = "test-invocation-nav-guard"
    bt.clear_known_nav_targets(invocation_id)
    yield invocation_id
    bt.clear_known_nav_targets(invocation_id)


def test_unseen_url_is_rejected(_isolated_invocation: str) -> None:
    with pytest.raises(ValueError, match="navigate_target_not_discovered"):
        bt._require_known_nav_target(
            _isolated_invocation, "https://your-app.com/checkout"
        )


def test_url_remembered_from_open_is_allowed(_isolated_invocation: str) -> None:
    bt._remember_nav_target(_isolated_invocation, "https://your-app.com/")
    bt._require_known_nav_target(_isolated_invocation, "https://your-app.com/")


def test_href_discovered_via_snapshot_is_allowed(_isolated_invocation: str) -> None:
    snapshot_text = "- [link] e12: [Shop](/shop) (link)"
    bt._remember_hrefs_from_snapshot_text(
        _isolated_invocation, snapshot_text, "https://your-app.com/"
    )
    bt._require_known_nav_target(_isolated_invocation, "https://your-app.com/shop")


def test_href_from_raw_html_snapshot_is_allowed(_isolated_invocation: str) -> None:
    snapshot_text = '<a href="/orders/transfer">Transfer</a>'
    bt._remember_hrefs_from_snapshot_text(
        _isolated_invocation, snapshot_text, "https://your-app.com/orders"
    )
    bt._require_known_nav_target(
        _isolated_invocation, "https://your-app.com/orders/transfer"
    )


def test_compact_tree_retains_real_links_when_embedding_index_is_unavailable(
    _isolated_invocation: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real DOM tree omits hrefs; navigation must use captured HTML."""
    from src.browser import snapshot_store
    from src.dom_parser import extract_page_tree

    html = '<html><body><a href="/orders">Orders</a></body></html>'
    text = extract_page_tree(html)
    assert "/orders" not in text

    def unavailable():
        raise ValueError("Embedding credentials are not configured")

    monkeypatch.setattr(snapshot_store, "get_snapshot_store", unavailable)
    bt._index_snapshot(
        _isolated_invocation,
        {
            "content": [{"type": "text", "text": text}],
            "details": {"url": "https://example.com/", "format": "parsed"},
            "capture_href_html": html,
        },
    )
    bt._require_known_nav_target(_isolated_invocation, "https://example.com/orders")


def test_configured_base_url_is_always_allowed(
    _isolated_invocation: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        settings, "DISCOVERY_PRODUCTION_BASE_URL", "https://your-app.com"
    )
    bt._require_known_nav_target(_isolated_invocation, "https://your-app.com")


def test_javascript_and_data_hrefs_are_never_remembered(
    _isolated_invocation: str,
) -> None:
    snapshot_text = '<a href="javascript:void(0)">Noop</a><a href="/legit">Legit</a>'
    bt._remember_hrefs_from_snapshot_text(
        _isolated_invocation, snapshot_text, "https://your-app.com/"
    )
    with pytest.raises(ValueError, match="navigate_target_not_discovered"):
        bt._require_known_nav_target(_isolated_invocation, "javascript:void(0)")
    bt._require_known_nav_target(_isolated_invocation, "https://your-app.com/legit")
