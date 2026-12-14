"""Table formatting utilities for Slack messages."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlparse

# Slack API limit: table blocks may not exceed 100 rows (including the header row)
MAX_TABLE_ROWS = 100

# Slack API limit: table blocks reject payloads whose total cell character
# count exceeds an internal "aggregate_table_characters" threshold (observed
# error: ``invalid_blocks`` with ``aggregate_table_characters``). The exact
# limit is undocumented; 8000 leaves headroom under the empirically observed
# cutoff (~12000) while still allowing reasonably wide tables per block.
MAX_TABLE_AGGREGATE_CHARS = 8000

_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)]+)\)")
_MD_MARKERS_RE = re.compile(r"[*_`]")


def clean_table_cell(text: str) -> str:
    """Clean markdown from table cells for plain-text display.

    Args:
        text: Raw cell content with potential markdown formatting

    Returns:
        Cleaned text suitable for Slack table blocks (never empty - uses " " as placeholder)

    """
    # Remove bold/italic/code markers
    text = _MD_MARKERS_RE.sub("", text)
    # Remove links [text](url) -> text
    text = _MD_LINK_RE.sub(r"\1", text)
    cleaned = text.strip()
    # Slack requires non-empty text, so use a space as placeholder for empty cells
    return cleaned if cleaned else " "


def _is_safe_http_url(url: str) -> bool:
    """Allow only http(s) absolute URLs for table-cell links."""
    try:
        parsed = urlparse(url.strip())
    except ValueError:
        return False
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def _cell_char_count(cell: dict[str, Any]) -> int:
    """Visible character count for aggregate_table_characters budgeting."""
    if cell.get("type") == "raw_text":
        return len(cell.get("text") or "")
    total = 0
    for section in cell.get("elements") or []:
        for el in section.get("elements") or []:
            total += len(el.get("text") or "")
    return total


def build_table_cell(text: str) -> dict[str, Any]:
    """Convert a markdown table cell into a Slack table cell object.

    Plain cells stay ``raw_text``. Cells with markdown links become ``rich_text``
    so Slack can render clickable hyperlinks (raw_text cannot).
    """
    rich_elements: list[dict[str, str]] = []
    last = 0
    has_link = False

    for match in _MD_LINK_RE.finditer(text):
        if match.start() > last:
            prefix = _MD_MARKERS_RE.sub("", text[last : match.start()])
            if prefix:
                rich_elements.append({"type": "text", "text": prefix})

        label, url = match.group(1), match.group(2)
        label_clean = _MD_MARKERS_RE.sub("", label)
        if _is_safe_http_url(url):
            has_link = True
            rich_elements.append(
                {
                    "type": "link",
                    "text": label_clean if label_clean else url,
                    "url": url.strip(),
                }
            )
        elif label_clean:
            # Drop unsafe/non-http URLs; keep the label as plain text.
            rich_elements.append({"type": "text", "text": label_clean})

        last = match.end()

    if not has_link:
        return {"type": "raw_text", "text": clean_table_cell(text)}

    if last < len(text):
        suffix = _MD_MARKERS_RE.sub("", text[last:])
        if suffix:
            rich_elements.append({"type": "text", "text": suffix})

    if not rich_elements:
        return {"type": "raw_text", "text": " "}

    return {
        "type": "rich_text",
        "elements": [{"type": "rich_text_section", "elements": rich_elements}],
    }


def convert_markdown_table_to_slack_table_block(
    markdown_table: str,
) -> list[dict] | None:
    """Convert a raw Markdown table string into Slack Table Block JSON structures.

    When the table exceeds MAX_TABLE_ROWS rows, it is split into multiple blocks.
    Each chunk repeats the header row so every block is self-contained.

    Args:
        markdown_table: Markdown table string with pipes and separators

    Returns:
        List of Slack table block dicts, or None if parsing fails.

    Example:
        Input:
        ```
        | Header 1 | Header 2 |
        |----------|----------|
        | Data 1   | [Slack](https://slack.com) |
        ```

        Output uses ``raw_text`` for plain cells and ``rich_text`` for linked ones.

    """
    lines = [line.strip() for line in markdown_table.strip().split("\n")]

    headers: list[dict[str, Any]] = []
    data: list[list[dict[str, Any]]] = []

    # Parse lines
    for line in lines:
        if "|" not in line:
            continue

        # Split by pipe
        cells = [c.strip() for c in line.split("|")]

        # Handle edge pipes
        if line.startswith("|") and cells:
            cells.pop(0)
        if line.endswith("|") and cells:
            cells.pop()

        # Check if it's a separator line (---|---)
        if all(re.match(r"^[-:\s]+$", c) for c in cells):
            continue

        cell_objs = [build_table_cell(c) for c in cells]

        if not cell_objs:
            continue

        if not headers:
            headers = cell_objs
        else:
            # Normalize row length - use space for empty cells (Slack requires non-empty text)
            if len(cell_objs) < len(headers):
                cell_objs += [{"type": "raw_text", "text": " "}] * (
                    len(headers) - len(cell_objs)
                )
            data.append(cell_objs[: len(headers)])

    if not headers:
        return None

    col_settings = [{"is_wrapped": True} for _ in headers]

    # Slack enforces two limits per table block:
    #   * at most MAX_TABLE_ROWS rows (including the header)
    #   * total cell character count under MAX_TABLE_AGGREGATE_CHARS
    # We chunk by both, repeating the header in every block so each remains
    # self-contained.
    max_data_rows = MAX_TABLE_ROWS - 1  # reserve one slot for the header
    header_chars = sum(_cell_char_count(h) for h in headers)

    blocks: list[dict] = []
    current_rows: list[list[dict[str, Any]]] = []
    current_chars = header_chars

    def _flush() -> None:
        if not current_rows and not blocks:
            # Always emit at least one block (header-only) for empty tables
            blocks.append(
                {
                    "type": "table",
                    "column_settings": col_settings,
                    "rows": [headers],
                }
            )
            return
        if not current_rows:
            return
        blocks.append(
            {
                "type": "table",
                "column_settings": col_settings,
                "rows": [headers, *current_rows],
            }
        )

    for row in data:
        row_chars = sum(_cell_char_count(cell) for cell in row)
        # Start a new block if adding this row would exceed either limit.
        # current_rows must contain at least one row before flushing, otherwise
        # a single oversize row would loop forever; oversize rows are accepted
        # into their own block as a best-effort fallback.
        would_exceed_rows = len(current_rows) + 1 > max_data_rows
        would_exceed_chars = (
            current_chars + row_chars > MAX_TABLE_AGGREGATE_CHARS and current_rows
        )
        if would_exceed_rows or would_exceed_chars:
            _flush()
            current_rows = []
            current_chars = header_chars
        current_rows.append(row)
        current_chars += row_chars

    _flush()

    return blocks
