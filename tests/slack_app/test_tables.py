"""Tests for Slack markdown table → Block Kit table conversion."""

from slack_app.formatters.tables import (
    build_table_cell,
    clean_table_cell,
    convert_markdown_table_to_slack_table_block,
)


def test_clean_table_cell_strips_link_to_label() -> None:
    assert clean_table_cell("[Docs](https://example.com)") == "Docs"


def test_build_table_cell_plain_stays_raw_text() -> None:
    cell = build_table_cell("hello **world**")
    assert cell == {"type": "raw_text", "text": "hello world"}


def test_build_table_cell_markdown_link_becomes_rich_text() -> None:
    cell = build_table_cell("[Docs](https://example.com/path)")
    assert cell["type"] == "rich_text"
    elements = cell["elements"][0]["elements"]
    assert elements == [
        {"type": "link", "text": "Docs", "url": "https://example.com/path"}
    ]


def test_build_table_cell_mixed_text_and_link() -> None:
    cell = build_table_cell("See [Docs](https://example.com) now")
    elements = cell["elements"][0]["elements"]
    assert elements == [
        {"type": "text", "text": "See "},
        {"type": "link", "text": "Docs", "url": "https://example.com"},
        {"type": "text", "text": " now"},
    ]


def test_build_table_cell_rejects_non_http_urls() -> None:
    cell = build_table_cell("[x](ftp://evil.example/path)")
    assert cell == {"type": "raw_text", "text": "x"}


def test_convert_table_preserves_links_in_cells() -> None:
    md = """
| Name | Link |
|------|------|
| Slack | [Home](https://slack.com) |
| Plain | no link |
"""
    blocks = convert_markdown_table_to_slack_table_block(md)
    assert blocks is not None
    assert len(blocks) == 1
    rows = blocks[0]["rows"]
    assert rows[1][1]["type"] == "rich_text"
    assert rows[1][1]["elements"][0]["elements"][0]["url"] == "https://slack.com"
    assert rows[2][1] == {"type": "raw_text", "text": "no link"}
