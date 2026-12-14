"""Generate Slack-native charts, with seaborn PNG fallback for PDF and scatter."""

import io
import re
import unicodedata
import uuid as _uuid
from pathlib import Path
from typing import Any

import matplotlib
import matplotlib.pyplot as plt
import seaborn as sns
from slack_sdk.errors import (
    SlackApiError,  # noqa: F401 — kept for future direct-upload fallback
)

# Non-interactive backend must be set before pyplot is used
from src.logging import get_logger

matplotlib.use("Agg")

from src.config.settings import settings  # noqa: E402

logger = get_logger(__name__)

# UUID-keyed store; avoids returning large base64 blobs to the LLM.
# Entries are consumed within the same agent turn — not persistent storage.
_chart_store: dict[str, bytes] = {}


def get_chart_bytes(chart_id: str) -> bytes | None:
    """Retrieve and remove chart bytes from the store by ID.

    Returns ``None`` if the ID is not found (already consumed or expired).
    """
    return _chart_store.pop(chart_id, None)


# Matches characters that matplotlib's default DejaVu Sans font cannot render
# (emoji, pictographs, dingbats, etc.)
_UNSUPPORTED_GLYPH_RE = re.compile(
    r"["
    r"\U0001F000-\U0001FFFF"
    r"\U00002600-\U000027BF"
    r"\U0000FE00-\U0000FE0F"
    r"\U0000200D"
    r"]",
    flags=re.UNICODE,
)


def _sanitize_label(label: str) -> str:
    """Strip glyphs unsupported by DejaVu Sans to prevent matplotlib font warnings."""
    cleaned = _UNSUPPORTED_GLYPH_RE.sub("", label)
    cleaned = "".join(c for c in cleaned if unicodedata.category(c) not in ("Cf", "Cs"))
    return cleaned.strip()


# Slack data_visualization caps (docs.slack.dev/reference/block-kit/blocks/data-visualization-block).
_SLACK_TITLE_MAX = 50
_SLACK_LABEL_MAX = 20
_SLACK_AXIS_LABEL_MAX = 50
_SLACK_POINTS_MAX = 20
_SLACK_PIE_MAX = 12
_SLACK_CARTESIAN_TYPES = frozenset({"bar", "line", "area"})


def _clip_slack(text: str, max_len: int) -> str:
    """Trim to Slack's per-field cap; empty becomes a space (labels cannot be blank)."""
    cleaned = (text or "").strip() or " "
    return cleaned[:max_len]


def _unique_slack_labels(labels: list[str]) -> list[str]:
    """Clip labels to 20 chars and disambiguate collisions so categories stay unique."""
    seen: dict[str, int] = {}
    out: list[str] = []
    for raw in labels:
        base = _clip_slack(raw, _SLACK_LABEL_MAX)
        count = seen.get(base, 0)
        seen[base] = count + 1
        if count == 0:
            out.append(base)
            continue
        suffix = f"~{count}"
        out.append(_clip_slack(raw, _SLACK_LABEL_MAX - len(suffix)) + suffix)
    return out


def _finite_pairs(
    x_labels: list[str], y_values: list[float]
) -> list[tuple[str, float]]:
    """Zip labels to finite floats, dropping NaN/inf/non-numeric values."""
    pairs: list[tuple[str, float]] = []
    for label, raw in zip(x_labels, y_values, strict=False):
        try:
            value = float(raw)
        except (TypeError, ValueError):
            continue
        if value != value or value in (float("inf"), float("-inf")):
            continue
        pairs.append((str(label), value))
    return pairs


def build_slack_data_visualization_block(
    *,
    chart_type: str,
    title: str,
    x_labels: list[str],
    y_values: list[float],
    x_axis_label: str = "",
    y_axis_label: str = "",
) -> dict[str, Any] | None:
    """Build a Slack ``data_visualization`` block, or ``None`` if it cannot fit.

    ponytail: Slack caps 20 points / 12 pie slices / 20-char labels. Truncate
    rather than fail; scatter and unsuitably empty series stay on the PNG path.
    ``barh`` maps to vertical ``bar`` (Slack has no horizontal bar).
    """
    slack_type = "bar" if chart_type == "barh" else chart_type
    if slack_type not in _SLACK_CARTESIAN_TYPES and slack_type != "pie":
        return None

    pairs = _finite_pairs(x_labels, y_values)
    if slack_type == "pie":
        pairs = [(label, value) for label, value in pairs if value > 0]
        pairs.sort(key=lambda item: item[1], reverse=True)
        pairs = pairs[:_SLACK_PIE_MAX]
        if not pairs:
            return None
        labels = _unique_slack_labels([item[0] for item in pairs])
        return {
            "type": "data_visualization",
            "title": _clip_slack(title, _SLACK_TITLE_MAX),
            "chart": {
                "type": "pie",
                "segments": [
                    {"label": label, "value": value}
                    for label, (_, value) in zip(labels, pairs, strict=True)
                ],
            },
        }

    # ponytail: first 20 points, input order kept. Upgrade: last-20 for
    # time series, top-20-by-value for bars, if users hit the cap often.
    pairs = pairs[:_SLACK_POINTS_MAX]
    if not pairs:
        return None
    labels = _unique_slack_labels([item[0] for item in pairs])
    series_name = _clip_slack(y_axis_label or title or "Series", _SLACK_LABEL_MAX)
    axis_config: dict[str, Any] = {"categories": labels}
    if x_axis_label.strip():
        axis_config["x_label"] = _clip_slack(x_axis_label, _SLACK_AXIS_LABEL_MAX)
    if y_axis_label.strip():
        axis_config["y_label"] = _clip_slack(y_axis_label, _SLACK_AXIS_LABEL_MAX)
    return {
        "type": "data_visualization",
        "title": _clip_slack(title, _SLACK_TITLE_MAX),
        "chart": {
            "type": slack_type,
            "series": [
                {
                    "name": series_name,
                    "data": [
                        {"label": label, "value": value}
                        for label, (_, value) in zip(labels, pairs, strict=True)
                    ],
                }
            ],
            "axis_config": axis_config,
        },
    }


def _annotate_bars(ax: plt.Axes, horizontal: bool = False) -> None:
    """Add value labels to each bar in a bar chart."""
    for patch in ax.patches:
        if horizontal:
            width = patch.get_width()
            if width == 0:
                continue
            ax.annotate(
                f"{width:,.0f}",
                xy=(width, patch.get_y() + patch.get_height() / 2),
                xytext=(5, 0),
                textcoords="offset points",
                ha="left",
                va="center",
                fontsize=10,
                color="#333333",
            )
        else:
            height = patch.get_height()
            if height == 0:
                continue
            ax.annotate(
                f"{height:,.0f}",
                xy=(patch.get_x() + patch.get_width() / 2, height),
                xytext=(0, 5),
                textcoords="offset points",
                ha="center",
                va="bottom",
                fontsize=10,
                color="#333333",
            )


def generate_and_send_chart(
    chart_type: str,
    title: str,
    x_labels: list[str],
    y_values: list[float],
    x_axis_label: str = "",
    y_axis_label: str = "",
    channel_id: str = "",
    thread_ts: str | None = None,
    color_palette: str = "Set2",
    post_to_slack: bool = True,
) -> str:
    """Generate a chart from numeric data and optionally upload it to Slack.

    **DEFAULT IS TEXT — NOT a chart.**
    For standalone Slack charts, call this tool ONLY when the user explicitly
    asks for a chart or visualization (e.g. "show me a chart", "visualize this",
    "give me a graph"). Do NOT generate a standalone Slack chart proactively
    just because the data contains numbers.

    Call this tool ONLY when one of the following is true:
    - The user explicitly asks for a chart or visualization.
    - You are building a PDF report and need chart data to embed inline — in
      this case pass ``post_to_slack=False`` so the chart is embedded in the
      PDF only and is NOT posted to Slack. You MUST still
      call ``generate_pdf_report`` afterwards; the chart call alone does NOT
      produce the PDF. For PDF charts, call this tool only when the user
      explicitly asked for charts or when the chart clearly adds value to
      the PDF content (e.g. time-series or comparison data that benefits
      from a visual).

    Do NOT call this tool automatically for every numeric finding. If the user
    asked for a PDF, do not generate a separate Slack chart unless they also
    requested one — just pass ``"[]"`` for ``charts`` to ``generate_pdf_report``
    when no charts are needed in the PDF.

    **PDF workflow:**  When building a PDF report, always call this tool with
    ``post_to_slack=False``.  The chart is generated and its ``_pending_chart_b64``
    and ``_pending_chart_marker`` values are returned for you to pass to
    ``generate_pdf_report``.  The chart will NOT be posted to Slack separately.

    **Standalone Slack chart:**  When the user explicitly asks for a chart (not a
    PDF), use the default ``post_to_slack=True``.  Bar, line, area, and pie
    charts are posted as native Slack ``data_visualization`` blocks after the
    text reply. Scatter (and a native-block fallback) still render as PNG.

    ``channel_id`` and ``thread_ts`` are resolved automatically from the current
    Slack session — leave them at their defaults and the tool handles everything.

    **Choosing the right chart type:**

    - ``"bar"``     : Vertical bar chart. Best for comparing a small number of
                      categories side by side (≤ ~10 items).
    - ``"barh"``    : Horizontal bar chart. Better than ``"bar"`` when category
                      labels are long or there are many categories (> 8 items).
                      Slack posts this as a vertical native bar (no horizontal).
    - ``"line"``    : Line chart with markers. Best for time-series or any
                      sequential / ordered data.
    - ``"area"``    : Filled area chart. Best for cumulative or volume-over-time
                      series.
    - ``"pie"``     : Pie chart. Best for showing part-to-whole proportions when
                      there are ≤ 6 slices.  ``x_axis_label`` / ``y_axis_label``
                      are ignored for this type.
    - ``"scatter"`` : Scatter plot. Best for showing the distribution or spread
                      of individual data points across categories. Posted as PNG.

    Args:
        chart_type: One of ``"bar"``, ``"barh"``, ``"line"``, ``"area"``,
            ``"pie"``, or ``"scatter"``.
        title: Chart title displayed above the chart.
        x_labels: Category / slice labels (one per data point).
        y_values: Numeric values (must match length of x_labels).
        x_axis_label: Descriptive label for the X axis (ignored for pie).
        y_axis_label: Descriptive label for the Y axis (ignored for pie).
        channel_id: Slack channel ID.  Leave as ``""`` to auto-resolve from session.
        thread_ts: Slack thread timestamp.  Leave as ``None`` to auto-resolve from
            session (posts as a thread reply).
        color_palette: Seaborn palette name.  Defaults to ``"Set2"`` (distinct
            per-category colours).  Other good options: ``"pastel"``,
            ``"muted"``, ``"tab10"``, ``"viridis"``.
        post_to_slack: When ``True`` (default), the chart is posted to Slack as a
            native chart block (PNG for scatter) after the text reply.  Set to
            ``False`` when building a PDF report — the chart is returned for PDF
            embedding only and will NOT appear in Slack as a separate chart.

    Returns:
        A confirmation string with the Slack file permalink on success, or a
        human-readable error description on failure.

    """
    # Resolve Slack context from ContextVars set on every agent run.
    resolved_channel = channel_id
    resolved_thread_ts = thread_ts
    if not resolved_channel or resolved_thread_ts is None:
        try:
            from slack_orchestrator.callbacks import (  # noqa: PLC0415
                get_channel_id_from_context,
                get_thread_id_from_context,
            )

            if not resolved_channel:
                resolved_channel = get_channel_id_from_context() or ""
            if resolved_thread_ts is None:
                resolved_thread_ts = get_thread_id_from_context()
        except ImportError:
            pass

    if not x_labels or not y_values:
        logger.warning(
            "chart.validate.error",
            reason="empty x_labels or y_values",
            chart_type=chart_type,
        )
        return {"result": "Error: x_labels and y_values must not be empty."}

    if len(x_labels) != len(y_values):
        logger.warning(
            "chart.validate.error",
            reason="length mismatch",
            chart_type=chart_type,
            x_labels_len=len(x_labels),
            y_values_len=len(y_values),
        )
        return {
            "result": (
                f"Error: x_labels length ({len(x_labels)}) must match "
                f"y_values length ({len(y_values)})."
            )
        }

    valid_types = {"bar", "barh", "line", "area", "pie", "scatter"}
    if chart_type not in valid_types:
        logger.warning(
            "chart.validate.error",
            reason="unsupported chart_type",
            chart_type=chart_type,
        )
        return {
            "result": (
                f"Error: chart_type '{chart_type}' is not supported. "
                f"Choose one of: {sorted(valid_types)}."
            )
        }

    chart_id = str(_uuid.uuid4())
    safe_filename = title.replace(" ", "_")[:80]
    marker = f"<!-- CHART:{safe_filename} -->"

    native_block = (
        build_slack_data_visualization_block(
            chart_type=chart_type,
            title=title,
            x_labels=x_labels,
            y_values=y_values,
            x_axis_label=x_axis_label,
            y_axis_label=y_axis_label,
        )
        if post_to_slack
        else None
    )
    if native_block is not None:
        logger.info(
            "chart.native.block",
            chart_id=chart_id,
            chart_type=chart_type,
            title=title,
            slack_type=native_block["chart"]["type"],
        )
        return {
            "result": (
                f"Chart '{title}' generated (chart_id={chart_id}). "
                f"It will be posted to Slack as a native chart after this turn "
                f"completes. Do NOT call ``generate_pdf_report`` unless the user "
                f"also explicitly requested a PDF."
            ),
            "_pending_chart_id": chart_id,
            "_pending_chart_title": title,
            "_pending_chart_block": native_block,
        }

    if not settings.SLACK_BOT_TOKEN:
        logger.warning("chart.validate.error", reason="SLACK_BOT_TOKEN not configured")
        return {
            "result": "Error: SLACK_BOT_TOKEN is not configured — cannot upload chart.",
        }

    safe_labels = [_sanitize_label(lbl) for lbl in x_labels]
    safe_title = _sanitize_label(title)
    safe_x_label = _sanitize_label(x_axis_label)
    safe_y_label = _sanitize_label(y_axis_label)

    # 30° rotation for ≤12 categories, 90° beyond to avoid label overlap.
    _n = len(safe_labels)
    _x_rotation = 90 if _n > 12 else 30
    _x_ha = "center" if _x_rotation == 90 else "right"
    _x_fontsize = 8 if _n > 20 else 10

    logger.info(
        "chart.render.start",
        chart_type=chart_type,
        title=title,
        num_points=len(x_labels),
        post_to_slack=post_to_slack,
    )

    buf = io.BytesIO()
    try:
        sns.set_theme(style="whitegrid", font_scale=1.1)
        palette = sns.color_palette(color_palette, len(safe_labels))
        indices = list(range(len(safe_labels)))

        if chart_type == "pie":
            total = sum(y_values)

            def _autopct(pct: float) -> str:
                return f"{pct:.1f}%" if pct >= 1.0 else ""

            fig, ax = plt.subplots(figsize=(9, 7))
            wedges, texts, autotexts = ax.pie(
                y_values,
                labels=None,
                colors=palette,
                autopct=_autopct,
                startangle=140,
                pctdistance=0.82,
                wedgeprops={"linewidth": 1.5, "edgecolor": "white"},
            )
            for autotext in autotexts:
                autotext.set_fontsize(10)
                autotext.set_color("white")
                autotext.set_fontweight("bold")
            ax.set_title(safe_title, fontsize=15, fontweight="bold", pad=18)
            # Only include legend entries for slices that are visible (>= 0.5%)
            visible = [
                (w, lbl)
                for w, lbl, v in zip(wedges, safe_labels, y_values)
                if total == 0 or (v / total) >= 0.005
            ]
            if visible:
                vis_wedges, vis_labels = zip(*visible)
                legend = ax.legend(
                    vis_wedges,
                    vis_labels,
                    title="Category",
                    loc="lower center",
                    bbox_to_anchor=(0.5, -0.12),
                    ncol=min(3, len(vis_labels)),
                    fontsize=9,
                    title_fontsize=10,
                    frameon=True,
                    edgecolor="#cccccc",
                )
                legend.get_frame().set_linewidth(0.8)

        elif chart_type == "bar":
            fig, ax = plt.subplots(figsize=(10, 6))
            sns.barplot(
                x=safe_labels,
                y=y_values,
                hue=safe_labels,
                palette=color_palette,
                legend=True,
                ax=ax,
                saturation=0.85,
            )
            _annotate_bars(ax)
            ax.set_xlabel(safe_x_label, fontsize=11, labelpad=8)
            ax.set_ylabel(safe_y_label, fontsize=11, labelpad=8)
            ax.set_title(safe_title, fontsize=15, fontweight="bold", pad=14)
            plt.xticks(rotation=_x_rotation, ha=_x_ha, fontsize=_x_fontsize)
            legend = ax.get_legend()
            if legend is not None:
                legend.set_title(
                    safe_x_label or "Category", prop={"size": 10, "weight": "bold"}
                )
                legend.set_bbox_to_anchor((1.01, 1))
                legend.set_loc("upper left")
                legend.get_frame().set_linewidth(0.8)
                legend.get_frame().set_edgecolor("#cccccc")
                for text in legend.get_texts():
                    text.set_fontsize(9)
            sns.despine(left=False, bottom=False)

        elif chart_type == "barh":
            fig, ax = plt.subplots(figsize=(10, max(5, len(safe_labels) * 0.55 + 1.5)))
            sns.barplot(
                y=safe_labels,
                x=y_values,
                hue=safe_labels,
                palette=color_palette,
                legend=True,
                ax=ax,
                orient="h",
                saturation=0.85,
            )
            _annotate_bars(ax, horizontal=True)
            ax.set_xlabel(safe_y_label, fontsize=11, labelpad=8)
            ax.set_ylabel(safe_x_label, fontsize=11, labelpad=8)
            ax.set_title(safe_title, fontsize=15, fontweight="bold", pad=14)
            plt.yticks(fontsize=10)
            legend = ax.get_legend()
            if legend is not None:
                legend.set_title(
                    safe_x_label or "Category", prop={"size": 10, "weight": "bold"}
                )
                legend.set_bbox_to_anchor((1.01, 1))
                legend.set_loc("upper left")
                legend.get_frame().set_linewidth(0.8)
                legend.get_frame().set_edgecolor("#cccccc")
                for text in legend.get_texts():
                    text.set_fontsize(9)
            sns.despine(left=False, bottom=False)

        elif chart_type in ("line", "area"):
            fig, ax = plt.subplots(figsize=(10, 6))
            line_color = palette[0] if len(palette) > 0 else "#4C72B0"
            ax.fill_between(indices, y_values, alpha=0.12, color=line_color)
            sns.lineplot(
                x=indices,
                y=y_values,
                ax=ax,
                color=line_color,
                marker="o",
                markersize=8,
                linewidth=2.5,
            )
            for i, (xi, yi) in enumerate(zip(indices, y_values)):
                ax.annotate(
                    f"{yi:,.0f}",
                    xy=(xi, yi),
                    xytext=(0, 8),
                    textcoords="offset points",
                    ha="center",
                    fontsize=9,
                    color="#333333",
                )
            ax.set_xticks(indices)
            ax.set_xticklabels(
                safe_labels, rotation=_x_rotation, ha=_x_ha, fontsize=_x_fontsize
            )
            ax.set_xlabel(safe_x_label, fontsize=11, labelpad=8)
            ax.set_ylabel(safe_y_label, fontsize=11, labelpad=8)
            ax.set_title(safe_title, fontsize=15, fontweight="bold", pad=14)
            line_legend = ax.legend(
                [
                    plt.Line2D(
                        [0],
                        [0],
                        color=line_color,
                        linewidth=2.5,
                        marker="o",
                        markersize=7,
                    )
                ],
                [safe_y_label or safe_title],
                fontsize=9,
                frameon=True,
                edgecolor="#cccccc",
                loc="upper left",
                bbox_to_anchor=(1.01, 1),
            )
            line_legend.get_frame().set_linewidth(0.8)
            sns.despine()

        elif chart_type == "scatter":
            fig, ax = plt.subplots(figsize=(10, 6))
            ax.scatter(
                indices,
                y_values,
                c=palette,
                s=120,
                edgecolors="white",
                linewidths=1.5,
                zorder=3,
            )
            for i, (xi, yi) in enumerate(zip(indices, y_values)):
                ax.annotate(
                    f"{yi:,.0f}",
                    xy=(xi, yi),
                    xytext=(0, 9),
                    textcoords="offset points",
                    ha="center",
                    fontsize=9,
                    color="#333333",
                )
            ax.set_xticks(indices)
            ax.set_xticklabels(
                safe_labels, rotation=_x_rotation, ha=_x_ha, fontsize=_x_fontsize
            )
            ax.set_xlabel(safe_x_label, fontsize=11, labelpad=8)
            ax.set_ylabel(safe_y_label, fontsize=11, labelpad=8)
            ax.set_title(safe_title, fontsize=15, fontweight="bold", pad=14)
            scatter_handles = [
                plt.Line2D(
                    [0],
                    [0],
                    marker="o",
                    color="w",
                    markerfacecolor=palette[i],
                    markersize=9,
                    label=lbl,
                )
                for i, lbl in enumerate(safe_labels)
            ]
            scatter_legend = ax.legend(
                handles=scatter_handles,
                title=safe_x_label or "Category",
                fontsize=9,
                title_fontsize=10,
                frameon=True,
                edgecolor="#cccccc",
                loc="upper left",
                bbox_to_anchor=(1.01, 1),
            )
            scatter_legend.get_frame().set_linewidth(0.8)
            sns.despine()

        plt.tight_layout(pad=1.8)
        fig.savefig(buf, format="png", dpi=160, bbox_inches="tight")
        buf.seek(0)
        image_bytes = buf.read()
    except Exception as exc:  # noqa: BLE001
        logger.error(
            "chart.render.error", chart_type=chart_type, title=title, error=str(exc)
        )
        return {"result": f"Error rendering chart: {exc}"}
    finally:
        plt.close("all")
        buf.close()

    # In-process store for same-turn PDF embedding.
    _chart_store[chart_id] = image_bytes

    # Also write to BROWSER_MEDIA_PATH for cross-container Slack uploads —
    # the Slack bot cannot access the ADK server's in-process memory.
    chart_url: str | None = None
    if post_to_slack:
        try:
            from src.utils.signed_url import sign_media_url  # noqa: PLC0415

            media_dir = Path(settings.BROWSER_MEDIA_PATH)
            media_dir.mkdir(parents=True, exist_ok=True)
            chart_file = media_dir / f"{chart_id}.png"
            chart_file.write_bytes(image_bytes)
            chart_url = sign_media_url(f"/browser-media/{chart_id}.png")
        except Exception as exc:  # noqa: BLE001
            logger.error("chart.persist.error", chart_id=chart_id, error=str(exc))

    logger.info(
        "chart.generate.success",
        chart_id=chart_id,
        chart_type=chart_type,
        title=title,
        post_to_slack=post_to_slack,
    )

    if post_to_slack:
        result_msg = (
            f"Chart '{title}' generated (chart_id={chart_id}). "
            f"It will be uploaded to Slack as an image after this turn completes. "
            f"Do NOT call ``generate_pdf_report`` unless the user also explicitly requested a PDF."
        )
    else:
        result_msg = (
            f"Chart '{title}' generated (chart_id={chart_id}). "
            f"It will NOT be posted to Slack separately (post_to_slack=False). "
            f"CRITICAL — you MUST now call ``generate_pdf_report`` in this same "
            f"response turn to produce the PDF. Do NOT emit any Slack text reply "
            f"before calling ``generate_pdf_report``. "
            f"Embed the marker `{marker}` verbatim in the PDF markdown ``content`` "
            f"at the exact position where this chart should appear inline. "
            f"Pass this chart's ``_pending_chart_id`` and ``_pending_chart_marker`` "
            f"in the ``charts`` JSON array to ``generate_pdf_report``. "
            f"Use ``chart_id`` as the key name (not ``b64``) when building the charts array. "
            f"NEVER copy the marker `{marker}` into your Slack text reply."
        )

    result: dict = {
        "result": result_msg,
        "_pending_chart_id": chart_id,
        "_pending_chart_filename": f"{safe_filename}.png",
        "_pending_chart_title": title,
        "_pending_chart_marker": marker,
    }

    if post_to_slack and chart_url:
        result["_pending_chart_url"] = chart_url
    elif not post_to_slack:
        result["_pending_chart_skip_slack"] = True

    return result
