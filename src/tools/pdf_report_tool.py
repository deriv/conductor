"""Tool for rendering an agent markdown report as a PDF and uploading it to Slack.

Inline chart placement
----------------------
When ``generate_and_send_chart`` is called as part of the same agent turn it
returns a ``_pending_chart_marker`` field — an HTML comment such as
``<!-- CHART:Monthly_Volume -->``.  The LLM should embed that marker verbatim
in the markdown at the exact position the chart should appear.  This tool
replaces every such marker with a base64-encoded ``<img>`` tag before rendering
to PDF, giving proper inline placement.  Charts whose marker is absent from the
content are appended at the end of the document.

Slack behaviour is unchanged — the HTML comment markers are never sent to Slack.

Channel / thread resolution
----------------------------
The Slack channel ID and thread timestamp are read automatically from the
authorization context (set on every agent run by ``set_authorization_context``).
Agents do not need to pass these values explicitly — calling
``generate_pdf_report(title=..., content=...)`` is sufficient.  Explicit
``channel`` / ``thread_ts`` arguments override the auto-detected values, which
is useful when the agent is certain of the target destination.
"""

from __future__ import annotations

import base64
import json
import logging
import re
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import mistune
from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError

from src.config.settings import settings
from src.logging import get_logger

logger = get_logger(__name__)

# Silence WeasyPrint/fontTools font-subsetting noise at module-import time.
# setup_logger() is not guaranteed to be called in every process that imports
# this module (e.g. the ADK server), so we set these levels unconditionally here.
logging.getLogger("fontTools").setLevel(logging.ERROR)
logging.getLogger("fontTools.subset").setLevel(logging.ERROR)
logging.getLogger("fontTools.ttLib").setLevel(logging.ERROR)
logging.getLogger("weasyprint").setLevel(logging.WARNING)
logging.getLogger("weasyprint.css").setLevel(logging.WARNING)

# ---------------------------------------------------------------------------
# Org brand icon — loaded once at import time from the project assets dir
# ---------------------------------------------------------------------------


def _load_org_icon_b64() -> str:
    """Return the org icon as a base64-encoded PNG string, or empty string on failure."""
    import base64  # noqa: PLC0415

    icon_path = Path(__file__).parent.parent / "assets" / "org_icon.png"
    try:
        return base64.b64encode(icon_path.read_bytes()).decode()
    except Exception:  # noqa: BLE001
        logger.warning("pdf.icon.load_error", path=str(icon_path))
        return ""


_ORG_ICON_B64: str = _load_org_icon_b64()

# ---------------------------------------------------------------------------
# HTML template
# ---------------------------------------------------------------------------

_HTML_TEMPLATE = """\
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8"/>
<style>
  @page {{
    size: A4;
    margin: 28mm 18mm 20mm 18mm;
    @bottom-center {{
      content: "Page " counter(page) " of " counter(pages);
      font-size: 9pt;
      color: #888;
    }}
  }}
  * {{ box-sizing: border-box; }}
  body {{
    font-family: "Helvetica Neue", Helvetica, Arial, sans-serif;
    font-size: 11pt;
    line-height: 1.55;
    color: #1a1a1a;
  }}
  /* ── Fixed page header ─────────────────────────────────────── */
  .page-header {{
    position: fixed;
    top: -20mm;
    left: 0;
    right: 0;
    height: 16mm;
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 0 0 2mm 0;
    border-bottom: 1px solid #d0d8e4;
  }}
  .page-header-brand {{
    display: flex;
    align-items: center;
    gap: 2mm;
    font-size: 9pt;
    font-weight: 700;
    color: #1a5fa8;
    letter-spacing: 0.3px;
    white-space: nowrap;
  }}
  .page-header-brand::before {{
    content: "";
    display: inline-block;
    width: 3px;
    height: 10pt;
    background: #1a5fa8;
    border-radius: 2px;
    flex-shrink: 0;
  }}
  .page-header-title {{
    font-size: 8.5pt;
    color: #555;
    text-align: center;
    flex: 1;
    padding: 0 4mm;
    overflow: hidden;
    white-space: nowrap;
    text-overflow: ellipsis;
  }}
  .page-header-logo {{
    height: 7mm;
    width: auto;
    flex-shrink: 0;
  }}
  /* ── Content ───────────────────────────────────────────────── */
  h1 {{ font-size: 20pt; margin: 0 0 4mm; color: #111; padding-bottom: 2mm; }}
  h2 {{ font-size: 15pt; margin: 6mm 0 2mm; color: #222; border-bottom: 1px solid #eee; padding-bottom: 1mm; }}
  h3 {{ font-size: 12pt; margin: 4mm 0 2mm; color: #333; }}
  h4, h5, h6 {{ font-size: 11pt; margin: 3mm 0 1mm; color: #444; }}
  p  {{ margin: 0 0 3mm; }}
  ul, ol {{ margin: 0 0 3mm 5mm; padding: 0; }}
  li {{ margin-bottom: 1mm; }}
  a {{ color: #1a73e8; text-decoration: none; }}
  code {{
    font-family: "Courier New", monospace;
    font-size: 9.5pt;
    background: #f5f5f5;
    padding: 0 1mm;
    border-radius: 1mm;
  }}
  pre {{
    background: #f5f5f5;
    border: 1px solid #e0e0e0;
    border-radius: 2mm;
    padding: 3mm;
    overflow-x: auto;
    margin: 0 0 3mm;
    font-size: 9pt;
    line-height: 1.4;
    page-break-inside: avoid;
  }}
  pre code {{ background: none; padding: 0; }}
  table {{
    width: 100%;
    table-layout: fixed;
    border-collapse: collapse;
    margin: 0 0 4mm;
    font-size: 9pt;
    page-break-inside: auto;
  }}
  thead {{ background: #f0f4f8; }}
  th, td {{
    border: 1px solid #d0d0d0;
    padding: 2mm 2mm;
    text-align: left;
    vertical-align: top;
    word-break: break-word;
    overflow-wrap: break-word;
  }}
  th {{ font-weight: 600; }}
  tr:nth-child(even) td {{ background: #fafafa; }}
  .pdf-wide-table {{
    page-break-inside: auto;
  }}
  .pdf-wide-table table {{
    width: 100%;
    table-layout: fixed;
    font-size: 7.5pt;
    margin: 0 0 3mm;
  }}
  .pdf-wide-table th,
  .pdf-wide-table td {{
    padding: 1mm 1.2mm;
  }}
  blockquote {{
    border-left: 3px solid #ccc;
    margin: 0 0 3mm 0;
    padding-left: 4mm;
    color: #555;
  }}
  hr {{ border: none; border-top: 1px solid #ddd; margin: 4mm 0; }}
  .chart-container {{
    width: 100%;
    max-height: 200mm;
    margin: 4mm 0;
    page-break-inside: avoid;
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
  }}
  .chart-container img {{
    display: block;
    margin: 0 auto;
    max-width: 100%;
    max-height: 200mm;
    width: auto;
    height: auto;
    object-fit: contain;
  }}
  .chart-caption {{
    font-size: 9pt;
    color: #555;
    margin-top: 1mm;
  }}
</style>
</head>
<body>
<div class="page-header">
  <span class="page-header-brand">Conductor</span>
  <span class="page-header-title">{title}</span>
  {org_logo_img}
</div>
<h1>{title}</h1>
{body}
</body>
</html>
"""

# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _slugify(text: str) -> str:
    """Return a filesystem-safe slug from *text*."""
    return re.sub(r"[^a-zA-Z0-9_-]", "_", text)[:80]


def _build_chart_map(charts_json: str) -> dict[str, dict[str, str]]:
    """Parse the *charts* JSON argument and return a marker → chart mapping.

    Each chart entry must have ``marker`` and either ``chart_id`` (preferred,
    resolved via the in-memory chart store) or a legacy ``b64`` field.  The
    ``title`` key is optional and used for the caption.
    """
    if not charts_json or charts_json.strip() in ("", "[]", "null"):
        return {}
    try:
        raw: list[dict[str, Any]] = json.loads(charts_json)
    except (json.JSONDecodeError, TypeError):
        logger.warning("pdf.chart_map.parse_error")
        return {}

    from src.tools.chart_tool import get_chart_bytes  # noqa: PLC0415

    chart_map: dict[str, dict[str, str]] = {}
    for entry in raw:
        marker = entry.get("marker", "").strip()
        b64 = entry.get("b64", "").strip()
        chart_id = entry.get("chart_id", "").strip()

        if not b64 and chart_id:
            img_bytes = get_chart_bytes(chart_id)
            if img_bytes:
                b64 = base64.b64encode(img_bytes).decode()
            else:
                logger.warning("pdf.chart_map.missing_chart", chart_id=chart_id)

        if marker and b64:
            chart_map[marker] = {"b64": b64, "title": entry.get("title", "")}
    return chart_map


def _img_tag(b64: str, title: str) -> str:
    """Return an HTML ``<div>`` with an inline base64 PNG and optional caption."""
    caption = f'<p class="chart-caption">{title}</p>' if title else ""
    return (
        f'<div class="chart-container">'
        f'<img src="data:image/png;base64,{b64}" alt="{title}"/>'
        f"{caption}"
        f"</div>"
    )


def _substitute_markers(
    html_body: str,
    chart_map: dict[str, dict[str, str]],
) -> tuple[str, list[str]]:
    """Replace ``<!-- CHART:... -->`` markers in *html_body* with inline images.

    Returns the updated HTML body and a list of marker keys that were **not**
    matched (their charts will be appended at the end of the document).
    """
    unmatched = list(chart_map.keys())
    for marker, info in chart_map.items():
        if marker in html_body:
            html_body = html_body.replace(
                marker, _img_tag(info["b64"], info["title"]), 1
            )
            if marker in unmatched:
                unmatched.remove(marker)
    return html_body, unmatched


# Patterns that identify conversational / interactive lines that should never
# appear in a PDF report (e.g. "Would you like a non-technical version?").
_CONVERSATIONAL_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"would you like", re.IGNORECASE),
    re.compile(r"reply\s+yes", re.IGNORECASE),
    re.compile(r"plain[- ]language\s+summary", re.IGNORECASE),
    re.compile(r"non[- ]technical\s+version", re.IGNORECASE),
    re.compile(r"I\s+will\s+generate\s+a\s+(plain|summary|non)", re.IGNORECASE),
)


def _strip_conversational_lines(content: str) -> str:
    """Remove lines from *content* that contain interactive/conversational text.

    Strips entire lines (including their trailing newline) whose text matches
    any of the patterns in ``_CONVERSATIONAL_PATTERNS``.  Blank lines left
    behind by the removal are collapsed so the layout remains clean.
    """
    filtered: list[str] = []
    for line in content.splitlines():
        if not any(pat.search(line) for pat in _CONVERSATIONAL_PATTERNS):
            filtered.append(line)
    # Collapse runs of more than one consecutive blank line.
    result_lines: list[str] = []
    prev_blank = False
    for line in filtered:
        is_blank = not line.strip()
        if is_blank and prev_blank:
            continue
        result_lines.append(line)
        prev_blank = is_blank
    return "\n".join(result_lines)


_MERMAID_FENCE_RE = re.compile(r"```mermaid\s*\n(.*?)\n```", re.DOTALL)


def _render_mermaid_in_content(content: str) -> str:
    """Replace mermaid fences in *content* with inline base64 PNG ``<img>`` divs."""
    from src.tools.mermaid_tool import render_mermaid_to_png  # noqa: PLC0415

    def _replace(m: re.Match) -> str:  # type: ignore[type-arg]
        png = render_mermaid_to_png(m.group(1))
        if not png:
            return m.group(0)
        b64 = base64.b64encode(png).decode()
        return (
            f'<div class="chart-container">'
            f'<img src="data:image/png;base64,{b64}" alt="Diagram"/>'
            f"</div>"
        )

    return _MERMAID_FENCE_RE.sub(_replace, content)


def _markdown_to_html(content: str) -> str:
    """Convert *content* (GitHub-flavoured markdown) to an HTML fragment.

    escape=False is intentional: raw HTML blocks injected before this call
    (chart <div><img> tags and rendered mermaid images) must pass through
    verbatim.  Regular markdown text with < or & is still escaped correctly
    by mistune — only block-level raw HTML is preserved as-is.
    """
    md = mistune.create_markdown(
        plugins=["table", "strikethrough", "task_lists"],
        renderer=mistune.HTMLRenderer(escape=False),
    )
    return md(content)  # type: ignore[call-arg]


# Top-level ``<table>…</table>`` blocks from markdown (mistune does not nest tables).
_HTML_TABLE_RE = re.compile(r"<table\b[^>]*>[\s\S]*?</table\s*>", re.IGNORECASE)


def _first_row_cell_count(table_html: str) -> int:
    """Count ``<th>`` / ``<td>`` cells in the first ``<tr>`` of a table fragment."""
    m = re.search(r"<tr\b[^>]*>([\s\S]*?)</tr\s*>", table_html, re.IGNORECASE)
    if not m:
        return 0
    return len(re.findall(r"<(?:th|td)\b", m.group(1), re.IGNORECASE))


def _apply_wide_table_wrappers(
    html_fragment: str,
    *,
    column_threshold: int | None = None,
) -> str:
    """Wrap wide tables for portrait-only typography (smaller type, tighter cells).

    Markdown tables from mistune are flat ``<table>`` blocks; this is a best-effort
    pass (no full HTML5 tree).  Colspan in the first row is not expanded.

    ``column_threshold`` defaults to ``settings.PDF_WIDE_TABLE_COLUMN_THRESHOLD``.
    """
    thr = (
        column_threshold
        if column_threshold is not None
        else settings.PDF_WIDE_TABLE_COLUMN_THRESHOLD
    )
    parts: list[str] = []
    pos = 0
    for m in _HTML_TABLE_RE.finditer(html_fragment):
        parts.append(html_fragment[pos : m.start()])
        block = m.group(0)
        n = _first_row_cell_count(block)
        if n >= thr:
            logger.debug("pdf.wide_table.wrap", columns=n, threshold=thr)
            parts.append(f'<div class="pdf-wide-table">{block}</div>')
        else:
            parts.append(block)
        pos = m.end()
    parts.append(html_fragment[pos:])
    return "".join(parts)


def _render_pdf(html: str) -> bytes:
    """Render *html* to PDF bytes using WeasyPrint."""
    from weasyprint import (
        HTML,  # noqa: PLC0415 — deferred so module loads without weasyprint
    )

    return HTML(string=html).write_pdf()


# ---------------------------------------------------------------------------
# ADK function tool
# ---------------------------------------------------------------------------


def generate_pdf_report(
    title: str,
    content: str,
    charts: str = "[]",
    channel: str = "",
    thread_ts: str = "",
) -> dict[str, str]:
    """Render a markdown report as a styled PDF and upload it to the Slack thread.

    **DEFAULT FORMAT IS SLACK TEXT — NOT PDF.**
    Call this tool ONLY when the user explicitly uses the word "PDF"
    (e.g. "generate a PDF report", "export as PDF", "give me a PDF").
    The word "report" alone is NOT a request for PDF; respond with a
    formatted Slack text reply instead.

    Generate all charts first (using ``generate_and_send_chart``), then call this
    tool with the report markdown and the chart data collected from those calls.

    The Slack channel and thread are resolved automatically from the current
    session context — you do NOT need to supply ``channel`` or ``thread_ts``
    unless you want to override the destination.

    Args:
        title:     Human-readable report title.  Used as the PDF heading and
                   filename (e.g. ``"Monthly Orders Summary – April 2026"``).
        content:   Full report body in markdown.  IMPORTANT: do NOT start
                   ``content`` with the report title or any heading that
                   repeats ``title`` — the title is already rendered as a
                   large ``<h1>`` heading automatically by the PDF template.
                   Begin ``content`` directly with the first section (e.g.
                   ``## Executive Summary`` or the opening paragraph).
                   Embed ``<!-- CHART:Filename -->`` markers (returned by
                   ``generate_and_send_chart`` as ``_pending_chart_marker``)
                   at the exact positions where each chart should appear
                   inline in the PDF.  Mermaid fenced code blocks, if present,
                   are automatically rendered to PNG and embedded inline — no
                   special handling is required by the caller.
                   For **tabular data**, prefer at most about **8 columns** per
                   table on portrait pages; split wide tool output into stacked
                   tables or pivot to a long/narrow layout so values stay faithful
                   to the source.  Tables with **9+ columns** in the first row (by
                   default — see ``PDF_WIDE_TABLE_COLUMN_THRESHOLD``) get slightly
                   smaller portrait typography as a fallback — this does not replace
                   sensible splitting.
        charts:    JSON array of chart objects collected from
                   ``generate_and_send_chart`` calls made in the same turn.
                   Each object **must** have:
                   - ``chart_id`` — the ``_pending_chart_id`` value returned by
                     ``generate_and_send_chart`` (a short UUID used to resolve
                     the chart image from the in-memory store)
                   - ``marker``   — the ``_pending_chart_marker`` value
                   - ``title``    — (optional) chart caption
                   Example::

                       [
                           {
                               "chart_id": "<_pending_chart_id value>",
                               "marker": "<!-- CHART:Monthly_Volume -->",
                               "title": "Monthly Volume",
                           }
                       ]

                   Pass ``"[]"`` (the default) if no charts were generated.
        channel:   (Optional) Override the Slack channel ID.  Leave empty to use
                   the channel from the current conversation context.
        thread_ts: (Optional) Override the Slack thread timestamp.  Leave empty
                   to use the thread from the current conversation context.

    Returns:
        A dict with a ``result`` key describing the outcome.

    """
    # Deferred import to avoid circular dependency:
    # pdf_report_tool → slack_orchestrator.callbacks → slack_orchestrator.logging
    # → business_rules.logging → business_rules.agent → factory → bundles → pdf_report_tool
    from slack_orchestrator.callbacks import (  # noqa: PLC0415
        get_channel_id_from_context,
        get_thread_id_from_context,
    )

    # Resolve channel / thread from context if not explicitly supplied
    resolved_channel = channel.strip() or get_channel_id_from_context() or ""
    resolved_thread_ts = thread_ts.strip() or get_thread_id_from_context() or ""

    try:
        _num_charts = (
            len(json.loads(charts)) if charts.strip() not in ("", "[]", "null") else 0
        )
    except (json.JSONDecodeError, TypeError):
        _num_charts = 0

    logger.info(
        "pdf.generate.start",
        title=title,
        num_charts=_num_charts,
        channel=resolved_channel or "(unresolved)",
    )

    if not resolved_channel:
        return {
            "result": (
                "Error: could not determine the Slack channel. "
                "Pass the channel ID explicitly as the 'channel' argument."
            )
        }

    bot_token = settings.SLACK_BOT_TOKEN
    if not bot_token:
        return {"result": "Error: SLACK_BOT_TOKEN is not configured."}

    chart_map = _build_chart_map(charts)
    content = _strip_conversational_lines(content)
    content = _render_mermaid_in_content(content)
    content, unmatched_markers = _substitute_markers(content, chart_map)
    html_body = _markdown_to_html(content)
    html_body = _apply_wide_table_wrappers(html_body)

    for marker in unmatched_markers:
        info = chart_map[marker]
        html_body += _img_tag(info["b64"], info["title"])

    # Wrap in full HTML document
    if _ORG_ICON_B64:
        org_logo_img = f'<img class="page-header-logo" src="data:image/png;base64,{_ORG_ICON_B64}" alt="Your Org"/>'
    else:
        org_logo_img = ""
    full_html = _HTML_TEMPLATE.format(
        title=title,
        org_logo_img=org_logo_img,
        body=html_body,
    )

    try:
        pdf_bytes = _render_pdf(full_html)
    except Exception as exc:
        logger.error("pdf.render.error", title=title, error=str(exc))
        return {"result": f"Error rendering PDF: {exc}"}

    # Optionally persist to BROWSER_MEDIA_PATH for debugging
    try:
        media_dir = Path(settings.BROWSER_MEDIA_PATH)
        media_dir.mkdir(parents=True, exist_ok=True)
        safe_title = _slugify(title)
        ts_suffix = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
        saved_path = media_dir / f"{safe_title}_{ts_suffix}.pdf"
        saved_path.write_bytes(pdf_bytes)
        logger.info("pdf.save.success", title=title, path=str(saved_path))
    except Exception:  # noqa: BLE001
        logger.debug("pdf.save.skip", reason="could not persist PDF to media dir")

    # Upload to Slack
    safe_title = _slugify(title)
    filename = f"{safe_title}.pdf"
    tmp_path: str | None = None

    try:
        client = WebClient(token=bot_token)
        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp:
            tmp.write(pdf_bytes)
            tmp_path = tmp.name

        upload_kwargs: dict[str, Any] = {
            "channel": resolved_channel,
            "file": tmp_path,
            "filename": filename,
            "title": title,
        }
        if resolved_thread_ts:
            upload_kwargs["thread_ts"] = resolved_thread_ts

        client.files_upload_v2(**upload_kwargs)
        logger.info(
            "pdf.upload.success",
            filename=filename,
            channel=resolved_channel,
            thread_ts=resolved_thread_ts,
        )
        return {
            "result": f"PDF report '{title}' has been uploaded to the Slack thread."
        }
    except SlackApiError as exc:
        logger.error(
            "pdf.upload.slack_error",
            filename=filename,
            error=exc.response["error"],
        )
        return {
            "result": f"PDF was rendered but Slack upload failed: {exc.response['error']}"
        }
    except Exception as exc:  # noqa: BLE001
        logger.error("pdf.upload.error", filename=filename, error=str(exc))
        return {"result": f"PDF was rendered but upload encountered an error: {exc}"}
    finally:
        if tmp_path:
            try:
                Path(tmp_path).unlink(missing_ok=True)
            except Exception:  # nosec B110  # noqa: BLE001
                pass
