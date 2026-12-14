"""Output compaction helpers for Datadog MCP tool responses.

Health analysis tasks (the ``*-health`` skills) only need aggregated data from
Datadog tool responses.  The raw payloads are large:

* ``get_datadog_metric``     → 2 000+ ``[timestamp, value]`` pairs per 7-day series
* ``search_datadog_logs``    → thousands of full log event objects
* ``search_datadog_monitors``→ full monitor objects (notifications, creator,
                                tags, options, message templates …)
* ``get_datadog_dashboard``  → full widget definitions with metric queries,
                                positions, visual config — 300 000+ tokens

This module provides per-tool compactors that extract only what the health
skills need, dropping the rest.  Each compactor is a pure function — no I/O,
no side effects — so it is easy to unit-test in isolation.

The public entry point :func:`compact_datadog_response` is safe to call on
*any* tool response: it always returns the original value unchanged when
parsing fails or the response shape is unrecognised.

:func:`compact_dashboard_response` is a **separate** always-on entry point for
``get_datadog_dashboard``.  Unlike the health compactors it is never gated by
``compact_for_health`` — the raw dashboard JSON is always too large to forward
to the LLM regardless of the analysis mode.

Supported tools
---------------
* ``get_datadog_metric``     → :func:`_compact_metric_response`
* ``search_datadog_logs``    → :func:`_compact_logs_response`
* ``search_datadog_monitors``→ :func:`_compact_monitors_response`
* ``search_datadog_events``  → pass-through (not used in health skills)
* ``get_datadog_dashboard``  → :func:`compact_dashboard_response` (always on)
* ``get_widget``             → :func:`compact_widget_response` (always on)

Response format handling
------------------------
ADK's MCPTool.run_async returns the MCP server content processed through
ADK's internal conversion.  For Datadog text/JSON responses the value that
reaches this layer is typically a JSON-serialised string.  Less commonly it
may already be a parsed dict or list.  Both forms are handled; anything else
is passed through unchanged.

``get_widget`` now returns a **widget-toolkit** envelope with
``structuredContent.widget_definition`` (authoritative metric queries) and
``structuredContent.widget_response`` (v2 timeseries / toplist data).
:func:`compact_widget_response` normalises that shape before compaction.
The query string in the compacted output always comes from
``widget_definition``, never from truncated ``default_label`` fields.
Human-readable row labels from ``requests[].text_formats`` (``replace.with``)
are applied to series ``label`` fields and echoed in ``label_replacements``.
"""

from __future__ import annotations

import json
import math
from collections import defaultdict
from datetime import UTC, datetime
from typing import Any

from src.config.settings import settings
from src.logging import get_logger

logger = get_logger(__name__)

# Default number of error signature groups returned in the compacted log
# summary.  Sourced from settings (``DATADOG_LOG_TOP_K``); callers can still
# override per-call via the ``top_k`` parameter on
# :func:`compact_datadog_response` and :func:`_compact_logs_response`.
DEFAULT_LOG_TOP_K: int = settings.DATADOG_LOG_TOP_K

# Default cap on raw metric data points retained in a compacted metric
# response.  Sourced from settings (``DATADOG_METRIC_MAX_POINTS``).  ``0`` means
# "aggregates only" — the raw ``pointlist`` is dropped entirely.  A positive
# value keeps a downsampled slice of the raw series (always including the first
# point, last point, and the peak) so the agent can inspect the actual shape
# while staying within a bounded context budget.
DEFAULT_METRIC_MAX_POINTS: int = settings.DATADOG_METRIC_MAX_POINTS

# Tools whose responses are compacted for health analysis.  Events are
# excluded deliberately: they are not used in *-health skills.
_COMPACTABLE_TOOLS = frozenset(
    {
        "get_datadog_metric",
        "search_datadog_logs",
        "search_datadog_monitors",
    }
)


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def compact_datadog_response(
    tool_name: str,
    response: Any,
    *,
    top_k: int = DEFAULT_LOG_TOP_K,
    compact_logs: bool = True,
    metric_max_points: int = DEFAULT_METRIC_MAX_POINTS,
) -> Any:
    """Return a compacted version of a Datadog tool response.

    Dispatches to the appropriate per-tool compactor based on ``tool_name``.
    Tools that are not in :data:`_COMPACTABLE_TOOLS` are returned unchanged.

    This function **never raises**: any parsing failure silently returns the
    original ``response`` so the agent can still process it.

    Args:
        tool_name: The Datadog MCP tool name (e.g. ``"get_datadog_metric"``).
        response:  The raw value returned by ``MCPTool.run_async``.
        top_k:     Maximum number of error-signature groups returned by the
                   log compactor.  Defaults to :data:`DEFAULT_LOG_TOP_K` (10).
                   Increase for agents that need broader coverage (e.g. 20),
                   decrease for stricter context budgets.
        compact_logs: When ``False``, ``search_datadog_logs`` responses are
                   returned **unchanged** (raw) while metrics and monitors are
                   still compacted.  Use this for agents that share one toolset
                   between health analysis and incident investigation and need
                   full log fidelity (individual lines, trace IDs) for
                   root-causing.  Defaults to ``True``.
        metric_max_points: Cap on raw metric data points retained per series in
                   a compacted ``get_datadog_metric`` response.  ``0`` (default)
                   keeps only the statistical aggregates.  A positive value also
                   returns a downsampled ``pointlist`` of at most this many
                   points (first, last, and peak always retained) so the agent
                   can see the actual time-series shape within a bounded budget.

    Returns:
        A compacted JSON string, or ``response`` unchanged on any error.

    """
    if tool_name not in _COMPACTABLE_TOOLS:
        return response

    # Leave logs raw when the caller opts out of log compaction; metrics and
    # monitors are still compacted.
    if tool_name == "search_datadog_logs" and not compact_logs:
        return response

    try:
        data, was_string = _parse_response(response)
        if data is None:
            return response

        if tool_name == "get_datadog_metric":
            compacted = _compact_metric_response(data, max_points=metric_max_points)
        elif tool_name == "search_datadog_logs":
            compacted = _compact_logs_response(data, top_k=top_k)
        elif tool_name == "search_datadog_monitors":
            compacted = _compact_monitors_response(data)
        else:
            return response

        return json.dumps(compacted) if was_string else compacted

    except Exception:  # noqa: BLE001
        logger.debug(
            "datadog_compaction: failed to compact '%s' response; passing through.",
            tool_name,
        )
        return response


# ---------------------------------------------------------------------------
# Dashboard compaction (always on — separate entry point)
# ---------------------------------------------------------------------------


def _compact_widget(widget: dict[str, Any]) -> dict[str, Any]:
    """Extract ``id``, ``type``, and ``title`` from a widget for a compact index.

    For group and powerpack widgets, ``definition.widgets`` (the children) is
    recursed so the full tab hierarchy is preserved.  The requests / queries
    are intentionally omitted from the dashboard index to keep it within the
    LLM context budget.      Agents call ``get_dashboard_widget(dashboard_id, widget_id, from_ts, to_ts)``
    after identifying the relevant widget from this index — definition
    resolution happens server-side inside that composite tool.

    Args:
        widget: A raw widget object from the Datadog dashboard API response.

    Returns:
        A minimal dict with ``id``, ``type``, ``title``, and optionally
        ``widgets`` (for container widgets).

    """
    definition = widget.get("definition") or {}
    w_type = definition.get("type", "unknown")
    title = definition.get("title") or definition.get("text", "Untitled")
    entry: dict[str, Any] = {
        "id": widget.get("id"),
        "type": w_type,
        "title": title,
    }
    children = definition.get("widgets")
    if children:
        entry["widgets"] = [_compact_widget(c) for c in children if isinstance(c, dict)]
    return entry


def _compact_dashboard_response(data: dict[str, Any]) -> dict[str, Any]:
    """Strip a full Datadog dashboard definition down to a widget index.

    Retains only the dashboard ID, title, and a recursively compacted widget
    tree.  Positions, metric queries, visual config, template variables, and
    all other dashboard-level keys are dropped.

    Args:
        data: A parsed Datadog dashboard API response dict.

    Returns:
        A minimal dict with ``dashboard_id``, ``title``, and ``widgets``.

    """
    return {
        "dashboard_id": data.get("id") or data.get("dashboard_id") or "",
        "title": data.get("title", ""),
        "widgets": [
            _compact_widget(w) for w in data.get("widgets", []) if isinstance(w, dict)
        ],
    }


def compact_dashboard_response(response: Any) -> Any:
    """Return a compacted widget index from a ``get_datadog_dashboard`` response.

    This is the **always-on** entry point for dashboard compaction.  Unlike
    :func:`compact_datadog_response` it is not gated by ``compact_for_health``
    — raw dashboard payloads consistently exceed 300 000 tokens and must
    always be compacted before reaching the LLM.

    The compacted output retains only ``dashboard_id``, ``title``, and a
    recursively compacted ``widgets`` list.  Each widget entry contains only
    ``id`` (integer, required for ``get_widget``), ``type``, and ``title``.
    Group and powerpack widgets additionally expose a ``widgets`` list of their
    leaf children.

    This function **never raises**: any parsing failure silently returns the
    original ``response`` so the agent can still attempt to process it.

    Args:
        response: The raw value returned by ``MCPTool.run_async`` for
                  ``get_datadog_dashboard``.  Accepts a JSON string or a
                  parsed dict; any other type is passed through unchanged.

    Returns:
        A compacted JSON string (when input was a string) or dict (when input
        was already parsed), or the original ``response`` on any error.

    """
    try:
        data, was_string = _parse_response(response)
        if not isinstance(data, dict):
            return response
        # The Datadog MCP server returns the dashboard JSON inside an ADK
        # CallToolResult envelope: structuredContent is null and the payload
        # lives in content[].text.  Unwrap it so the widget tree is reachable;
        # without this the compactor sees no top-level "widgets" key and emits
        # an empty index (which the agent reports as an "empty index").
        if "widgets" not in data:
            inner = _extract_text_payload(data)
            if isinstance(inner, dict):
                data = inner
            if "widgets" not in data and isinstance(data.get("dashboard"), dict):
                data = data["dashboard"]
        compacted = _compact_dashboard_response(data)
        return json.dumps(compacted) if was_string else compacted
    except Exception:  # noqa: BLE001
        logger.debug(
            "datadog_compaction: failed to compact 'get_datadog_dashboard' response; "
            "passing through.",
        )
        return response


# ---------------------------------------------------------------------------
# Widget compaction (always on — separate entry point)
# ---------------------------------------------------------------------------


def _compact_widget_series(
    series: dict[str, Any],
    max_points: int = 0,
    label_replacements: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Compact one Datadog v1 metrics-query series to statistical aggregates.

    Extracts a human-readable label from ``tag_set``, computes
    avg / min / max / p50 / p95 / p99 / trend from the ``pointlist``, and
    drops all verbose metadata (``unit``, ``expression``, ``scope``,
    ``interval``, etc.).

    Reuses the existing :func:`_percentile`, :func:`_ms_to_iso`,
    :func:`_metric_trend`, and :func:`_downsample_points` helpers.

    Args:
        series:     One raw series object from the Datadog v1 metrics API.
        max_points: When > 0, attach a downsampled ``pointlist`` of at most
                    this many points (first, last, and peak always kept).

    Returns:
        A minimal dict with ``label``, ``metric``, ``aggr``,
        ``data_points_sampled``, and ``stats``.  Series with no valid points
        return ``stats: null``.

    """
    tag_set: list[str] = series.get("tag_set") or []
    if tag_set:
        # tag_set[0] is "key:value" — keep only the value part as the label.
        raw = tag_set[0]
        label = raw.split(":", 1)[-1] if ":" in raw else raw
    else:
        label = series.get("scope", "")

    label = _apply_label_replacements(label, label_replacements)

    entry: dict[str, Any] = {
        "label": label,
        "metric": series.get("metric", ""),
        "aggr": series.get("aggr", ""),
    }

    pointlist: list[list[float]] = series.get("pointlist") or []
    valid_points = [p for p in pointlist if p and p[1] is not None]

    if not valid_points:
        entry["data_points_sampled"] = 0
        entry["stats"] = None
        return entry

    values = sorted(p[1] for p in valid_points)
    total = len(valid_points)
    avg_val = sum(values) / total
    max_val = values[-1]
    max_ts_ms = max(p[0] for p in valid_points if p[1] == max_val)

    sorted_by_time = sorted(valid_points, key=lambda p: p[0])
    mid = total // 2
    first_half_avg = (
        sum(p[1] for p in sorted_by_time[:mid]) / mid if mid > 0 else avg_val
    )
    second_half_avg = (
        sum(p[1] for p in sorted_by_time[mid:]) / (total - mid)
        if total - mid > 0
        else avg_val
    )

    entry["data_points_sampled"] = total
    entry["stats"] = {
        "avg": round(avg_val, 4),
        "min": round(values[0], 4),
        "max": round(max_val, 4),
        "max_at": _ms_to_iso(max_ts_ms),
        "p50": round(_percentile(values, 50), 4),
        "p95": round(_percentile(values, 95), 4),
        "p99": round(_percentile(values, 99), 4),
        "trend": _metric_trend(first_half_avg, second_half_avg),
    }

    if max_points > 0:
        peak_index = max(range(total), key=lambda i: sorted_by_time[i][1])
        sampled = _downsample_points(sorted_by_time, max_points, peak_index)
        entry["pointlist"] = sampled
        entry["points_returned"] = len(sampled)

    return entry


def _group_by_from_query(query: str) -> list[str]:
    """Extract group-by tag names from a Datadog metric query string."""
    marker = " by {"
    if marker not in query:
        return []
    suffix = query.split(marker, 1)[1]
    if not suffix.endswith("}"):
        return []
    return [tag.strip() for tag in suffix[:-1].split(",") if tag.strip()]


def _metric_parts_from_query(query: str) -> tuple[str, str]:
    """Return ``(metric_name, aggregator)`` parsed from a metric query."""
    if ":" not in query:
        return "", ""
    aggr, rest = query.split(":", 1)
    metric = rest.split("{", 1)[0]
    return metric, aggr


def _label_from_group_tags(group_tags: list[str]) -> str:
    """Return the human-readable label from a Datadog ``group_tags`` entry."""
    if not group_tags:
        return ""
    raw = group_tags[0]
    return raw.split(":", 1)[-1] if ":" in raw else raw


def _resolve_query_string(query_key: str, result: dict[str, Any]) -> str:
    """Prefer the inner ``query`` field over a formula-name dict key."""
    inner = result.get("query")
    if isinstance(inner, str) and inner:
        return inner
    return query_key


def _extract_widget_query_specs(
    widget_definition: dict[str, Any],
) -> list[dict[str, Any]]:
    """Return ordered query specs from a widget definition ``requests`` block."""
    specs: list[dict[str, Any]] = []
    requests = widget_definition.get("requests") or []
    if isinstance(requests, dict):
        requests = list(requests.values())
    for req in requests:
        if not isinstance(req, dict):
            continue
        raw_queries = req.get("queries") or []
        if isinstance(raw_queries, dict):
            raw_queries = list(raw_queries.values())
        for q in raw_queries:
            if isinstance(q, dict) and isinstance(q.get("query"), str) and q["query"]:
                specs.append(q)
    return specs


def _extract_widget_formulas(widget_definition: dict[str, Any]) -> list[str]:
    """Return ordered formula strings from a widget definition ``requests`` block."""
    formulas: list[str] = []
    requests = widget_definition.get("requests") or []
    if isinstance(requests, dict):
        requests = list(requests.values())
    for req in requests:
        if not isinstance(req, dict):
            continue
        raw_formulas = req.get("formulas") or []
        if isinstance(raw_formulas, dict):
            raw_formulas = list(raw_formulas.values())
        for formula_entry in raw_formulas:
            if not isinstance(formula_entry, dict):
                continue
            formula = formula_entry.get("formula")
            if isinstance(formula, str) and formula:
                formulas.append(formula)
    return formulas


def _compact_query_value_result(
    *,
    widget_definition: dict[str, Any],
    attributes: dict[str, Any],
    query_specs: list[dict[str, Any]],
    to_ts: int | None,
    label_replacements: dict[str, str] | None,
) -> dict[str, Any]:
    """Compact a ``query_value_data`` block to one query-result entry.

    Formula-based ``query_value`` widgets return a single computed scalar in
    ``attributes.value`` rather than per-query time series.  Underlying metric
    queries are preserved in ``component_queries`` when a formula is present.
    """
    formulas = _extract_widget_formulas(widget_definition)
    formula = formulas[0] if len(formulas) == 1 else None
    component_queries = [
        spec["query"]
        for spec in query_specs
        if isinstance(spec.get("query"), str) and spec["query"]
    ]
    query_ref = formula or (component_queries[0] if len(component_queries) == 1 else "")

    series: list[dict[str, Any]] = []
    value = attributes.get("value")
    if value is not None:
        series.append(
            _compact_scalar_value(
                float(value),
                "",
                query_ref,
                to_ts,
                label_replacements,
            )
        )

    entry: dict[str, Any] = {
        "query": query_ref,
        "group_by": [],
        "series": series,
    }
    if formula:
        entry["formula"] = formula
    if formula and component_queries:
        entry["component_queries"] = component_queries
    unit = attributes.get("unit")
    if unit is not None:
        entry["unit"] = unit
    return entry


def _extract_label_replacements(widget_definition: dict[str, Any]) -> dict[str, str]:
    """Build a raw-value → display-label map from widget ``text_formats``.

    Datadog query-table and toplist widgets often store human-readable names
    in ``requests[].text_formats`` rather than in the query response.  Each
    rule matches a raw group value (``match.value``) and replaces it with a
    display string (``replace.with``).  Compaction drops the ``requests``
    block, so this map must be extracted before labels are built.
    """
    replacements: dict[str, str] = {}
    requests = widget_definition.get("requests") or []
    if isinstance(requests, dict):
        requests = list(requests.values())
    for req in requests:
        if not isinstance(req, dict):
            continue
        text_formats = req.get("text_formats") or []
        if not isinstance(text_formats, list):
            continue
        for column_formats in text_formats:
            if not isinstance(column_formats, list):
                continue
            for fmt in column_formats:
                if not isinstance(fmt, dict):
                    continue
                match = fmt.get("match")
                replace = fmt.get("replace")
                if not isinstance(match, dict) or not isinstance(replace, dict):
                    continue
                raw_value = match.get("value")
                display = replace.get("with")
                if (
                    isinstance(raw_value, str)
                    and raw_value
                    and isinstance(display, str)
                ):
                    replacements[raw_value] = display
    return replacements


def _apply_label_replacements(
    label: str,
    replacements: dict[str, str] | None,
) -> str:
    """Return ``label`` with any Datadog ``text_formats`` replacement applied."""
    if not label or not replacements:
        return label
    return replacements.get(label, label)


def _compact_scalar_value(
    value: float,
    label: str,
    query: str,
    to_ts: int | None,
    label_replacements: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Build a single-value series entry for scalar / toplist widgets."""
    metric, aggr = _metric_parts_from_query(query)
    max_at = _ms_to_iso(int(to_ts) * 1000) if to_ts is not None else ""
    val = round(float(value), 4)
    return {
        "label": _apply_label_replacements(label, label_replacements),
        "metric": metric,
        "aggr": aggr,
        "data_points_sampled": 1,
        "stats": {
            "avg": val,
            "min": val,
            "max": val,
            "max_at": max_at,
            "p50": val,
            "p95": val,
            "p99": val,
            "trend": "stable",
        },
    }


def _compact_v2_timeseries_attributes(
    attributes: dict[str, Any],
    query: str,
    max_points: int,
    label_replacements: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Compact v2 ``plain_timeseries_data`` attributes to per-series stats."""
    series_meta = attributes.get("series") or []
    times = attributes.get("times") or []
    values = attributes.get("values") or []
    if not series_meta or not times or not values:
        return []

    metric, aggr = _metric_parts_from_query(query)
    compacted: list[dict[str, Any]] = []
    for idx, meta in enumerate(series_meta):
        if not isinstance(meta, dict) or idx >= len(values):
            continue
        row = values[idx]
        if not isinstance(row, list):
            continue
        pointlist = [[float(t), float(v)] for t, v in zip(times, row) if v is not None]
        v1_series = {
            "tag_set": meta.get("group_tags") or [],
            "metric": metric,
            "aggr": aggr,
            "pointlist": pointlist,
            "scope": (meta.get("group_tags") or [""])[0],
        }
        compacted.append(
            _compact_widget_series(v1_series, max_points, label_replacements)
        )
    return compacted


def _compact_v2_toplist_inputs(
    inputs: list[dict[str, Any]],
    query: str,
    to_ts: int | None,
    label_replacements: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Compact v2 ``tree_data`` toplist inputs to per-namespace stats."""
    compacted: list[dict[str, Any]] = []
    for item in inputs:
        if not isinstance(item, dict):
            continue
        value = item.get("value")
        if value is None:
            continue
        metadata = item.get("metadata") or {}
        group_tags = metadata.get("groupTags") or metadata.get("group_tags") or []
        label = _label_from_group_tags(group_tags)
        if not label:
            default = item.get("defaultLabel") or item.get("default_label") or ""
            label = default.split(":", 1)[-1] if ":" in default else default
        compacted.append(
            _compact_scalar_value(float(value), label, query, to_ts, label_replacements)
        )
    return compacted


def _flatten_group_cell(cell: Any) -> str:
    """Return a scalar group-cell value as a plain string.

    Datadog scalar responses nest each group value in a single-item list,
    e.g. ``["xano-xd4b-..."]``.  Non-list cells are returned stringified.
    """
    if isinstance(cell, list):
        return str(cell[0]) if cell else ""
    return str(cell)


# Column-kind / column-type vocabularies used by the two scalar response
# shapes Datadog emits:
#   * direct v2 ``/api/v2/query/scalar`` API → columns carry ``type``
#     (``"group"`` / ``"number"``)
#   * widget-toolkit ``table_data_frame`` (MCP ``get_widget``) → columns carry
#     ``kind`` (``"string_list"`` for groups, ``"scalar"`` for values) and an
#     ``id`` instead of a ``type``.
_SCALAR_GROUP_KINDS = frozenset({"string", "string_list", "group"})
_SCALAR_NUMBER_KINDS = frozenset(
    {"scalar", "number", "double", "float", "int", "long", "unit"}
)


def _is_scalar_group_column(col: dict[str, Any]) -> bool:
    return col.get("type") == "group" or col.get("kind") in _SCALAR_GROUP_KINDS


def _is_scalar_number_column(col: dict[str, Any]) -> bool:
    return col.get("type") == "number" or col.get("kind") in _SCALAR_NUMBER_KINDS


def _compact_v2_scalar_columns(
    attributes: dict[str, Any],
    query: str,
    to_ts: int | None,
    label_replacements: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Compact a scalar ``columns`` block to per-row stats.

    Scalar widgets (``query_table``, ``query_value``) return their data as a
    list of columns rather than time-series points.  Two shapes occur in the
    wild and both are handled here:

    Direct v2 scalar API (``/api/v2/query/scalar``)::

        "columns": [
          {"name": "kube_namespace", "type": "group",  "values": [["ns-a"], ...]},
          {"name": "query1",         "type": "number", "values": [123.0, ...]}
        ]

    Widget-toolkit ``table_data_frame`` (MCP ``get_widget``)::

        "columns": [
          {"id": "kube_namespace", "kind": "string_list", "values": [["ns-a"], ...]},
          {"id": "query1",         "kind": "scalar",      "values": [123.0, ...]}
        ]

    The group column supplies the row labels (namespace values, nested as
    single-item lists) and the number column supplies the metric values, paired
    by row index.  Single-value widgets may omit the group column; in that case
    each value is emitted as an unlabeled entry.  Returns one entry per row via
    :func:`_compact_scalar_value`.
    """
    columns = attributes.get("columns") or []
    if not isinstance(columns, list):
        return []

    group_col: dict[str, Any] | None = None
    number_col: dict[str, Any] | None = None
    for col in columns:
        if not isinstance(col, dict):
            continue
        if group_col is None and _is_scalar_group_column(col):
            group_col = col
        elif number_col is None and _is_scalar_number_column(col):
            number_col = col

    if number_col is None:
        return []

    number_values = number_col.get("values") or []
    group_values = group_col.get("values") if group_col else None

    compacted: list[dict[str, Any]] = []
    for idx, value in enumerate(number_values):
        if value is None:
            continue
        if group_values is not None and idx < len(group_values):
            label = _flatten_group_cell(group_values[idx])
        else:
            label = ""
        compacted.append(
            _compact_scalar_value(float(value), label, query, to_ts, label_replacements)
        )
    return compacted


def _normalise_request_results_envelope(data: dict[str, Any]) -> dict[str, Any]:
    """Normalise a ``{widget_definition, request_results}`` envelope.

    The composite ``get_dashboard_widget`` tool (and the manual
    ``scripts/test_get_widget.py`` simulator) present widget data as a
    top-level ``request_results`` list rather than the widget-toolkit
    ``structuredContent.widget_response`` shape.  Each entry wraps a raw
    Datadog query API response under ``data`` (``data.data`` for the v2
    scalar/timeseries APIs).  This converts the envelope into the
    ``structured`` dict that :func:`_compact_structured_widget_content`
    consumes so both shapes share one compaction path.
    """
    blocks: list[Any] = []
    for entry in data.get("request_results") or []:
        if not isinstance(entry, dict):
            continue
        inner = entry.get("data")
        if isinstance(inner, dict) and isinstance(inner.get("data"), dict):
            blocks.append(inner["data"])
        elif inner is not None:
            blocks.append(inner)

    return {
        "dashboard_id": data.get("dashboard_id", ""),
        "widget_id": data.get("widget_id"),
        "from_ts": data.get("from_ts"),
        "to_ts": data.get("to_ts"),
        "widget_definition": data.get("widget_definition") or {},
        "widget_response": {"data": blocks},
    }


def _compact_structured_widget_content(
    structured: dict[str, Any],
    max_points: int,
) -> dict[str, Any]:
    """Compact the Datadog widget-toolkit ``structuredContent`` payload."""
    widget_definition = structured.get("widget_definition") or {}
    widget_response = structured.get("widget_response") or {}
    from_ts = structured.get("from_ts")
    to_ts = structured.get("to_ts")

    time_window: dict[str, str] = {}
    if from_ts is not None:
        time_window["from"] = _ms_to_iso(int(from_ts) * 1000)
    if to_ts is not None:
        time_window["to"] = _ms_to_iso(int(to_ts) * 1000)

    query_specs = _extract_widget_query_specs(widget_definition)
    label_replacements = _extract_label_replacements(widget_definition)
    response_data = widget_response.get("data") or []
    if not isinstance(response_data, list):
        response_data = []

    query_value_block = next(
        (
            block
            for block in response_data
            if isinstance(block, dict) and block.get("type") == "query_value_data"
        ),
        None,
    )
    if query_value_block is not None:
        queries_out = [
            _compact_query_value_result(
                widget_definition=widget_definition,
                attributes=query_value_block.get("attributes") or {},
                query_specs=query_specs,
                to_ts=int(to_ts) if to_ts is not None else None,
                label_replacements=label_replacements,
            )
        ]
    else:
        queries_out = _compact_structured_widget_queries(
            query_specs=query_specs,
            response_data=response_data,
            max_points=max_points,
            to_ts=to_ts,
            label_replacements=label_replacements,
        )

    widget_type = widget_definition.get("type", "")
    widget_title = widget_definition.get("title") or widget_definition.get("text") or ""

    result: dict[str, Any] = {
        "dashboard_id": structured.get("dashboard_id", ""),
        "widget_id": structured.get("widget_id"),
        "widget_title": widget_title,
        "widget_type": widget_type,
        "time_window": time_window,
        "queries": queries_out,
    }
    if label_replacements:
        result["label_replacements"] = label_replacements
    return result


def _compact_structured_widget_queries(
    *,
    query_specs: list[dict[str, Any]],
    response_data: list[Any],
    max_points: int,
    to_ts: Any,
    label_replacements: dict[str, str] | None,
) -> list[dict[str, Any]]:
    """Compact per-query response blocks for structured widget-toolkit payloads."""
    queries_out: list[dict[str, Any]] = []
    for spec_idx, spec in enumerate(query_specs):
        query = spec["query"]
        group_by = _group_by_from_query(query)
        series: list[dict[str, Any]] = []

        if spec_idx < len(response_data):
            block = response_data[spec_idx]
        elif response_data:
            block = response_data[0]
        else:
            block = {}

        if isinstance(block, dict):
            attrs = block.get("attributes") or {}
            block_type = block.get("type", "")
            if block_type == "plain_timeseries_data" or attrs.get("times"):
                series = _compact_v2_timeseries_attributes(
                    attrs, query, max_points, label_replacements
                )
            elif block_type == "tree_data" or attrs.get("inputs"):
                series = _compact_v2_toplist_inputs(
                    attrs.get("inputs") or [],
                    query,
                    int(to_ts) if to_ts is not None else None,
                    label_replacements,
                )
            elif block_type in ("scalar_response", "table_data_frame") or attrs.get(
                "columns"
            ):
                series = _compact_v2_scalar_columns(
                    attrs,
                    query,
                    int(to_ts) if to_ts is not None else None,
                    label_replacements,
                )

        queries_out.append({"query": query, "group_by": group_by, "series": series})

    return queries_out


def _compact_widget_query_result(
    query_str: str,
    result: dict[str, Any],
    max_points: int,
    label_replacements: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Compact one query's data from a ``get_widget`` response.

    Retains the query string, group-by dimensions, and a list of compacted
    series (one per group-by value).  Drops ``status``, ``res_type``,
    ``resp_version``, ``from_date``, ``to_date``, ``values``, ``times``,
    and ``message``.

    Args:
        query_str:  The metric query string (key in the outer ``queries`` dict).
        result:     The value for that key — a Datadog v1 metrics API response.
        max_points: Forwarded to :func:`_compact_widget_series`.

    Returns:
        A dict with ``query``, ``group_by``, and ``series``.

    """
    raw_series = result.get("series") or []
    compacted_series = [
        _compact_widget_series(s, max_points, label_replacements)
        for s in raw_series
        if isinstance(s, dict)
    ]
    return {
        "query": _resolve_query_string(query_str, result),
        "group_by": result.get("group_by") or [],
        "series": compacted_series,
    }


def _compact_widget_response(data: dict[str, Any], max_points: int) -> dict[str, Any]:
    """Strip a full ``get_widget`` result down to statistical aggregates.

    Preserves top-level widget identity fields, converts epoch-second
    timestamps to a human-readable ``time_window`` dict, and compacts the
    ``queries`` map into a list of :func:`_compact_widget_query_result`
    outputs.

    When the ``queries`` key is absent (e.g. static text, SLO, or log
    widget) the data dict is returned unchanged so agents can still read it.

    Args:
        data:       A parsed ``get_widget`` response dict.
        max_points: Forwarded to the series compactor.

    Returns:
        A minimal dict with ``dashboard_id``, ``widget_id``,
        ``widget_title``, ``widget_type``, ``time_window``, and ``queries``.

    """
    queries_raw = data.get("queries")
    if queries_raw is None:
        return data

    time_from = data.get("time_from")
    time_to = data.get("time_to")
    time_window: dict[str, str] = {}
    if time_from is not None:
        time_window["from"] = _ms_to_iso(time_from * 1000)
    if time_to is not None:
        time_window["to"] = _ms_to_iso(time_to * 1000)

    label_replacements = _extract_label_replacements(
        data.get("widget_definition") or {}
    )
    compacted_queries = [
        _compact_widget_query_result(q_str, q_result, max_points, label_replacements)
        for q_str, q_result in queries_raw.items()
        if isinstance(q_result, dict)
    ]

    result: dict[str, Any] = {
        "dashboard_id": data.get("dashboard_id", ""),
        "widget_id": data.get("widget_id"),
        "widget_title": data.get("widget_title", ""),
        "widget_type": data.get("widget_type", ""),
        "time_window": time_window,
        "queries": compacted_queries,
    }
    if label_replacements:
        result["label_replacements"] = label_replacements
    return result


def compact_widget_response(response: Any, max_points: int = 0) -> Any:
    """Return a compacted stats summary from a ``get_widget`` response.

    This is the **always-on** entry point for widget compaction.  Like
    :func:`compact_dashboard_response` it is not gated by
    ``compact_for_health`` — raw widget payloads contain dense ``pointlist``
    arrays (one point per resolution interval per series) that can exceed
    practical context budgets when a dashboard has many group-by dimensions.

    The compacted output replaces every ``pointlist`` with statistical
    aggregates (avg, min, max, p50, p95, p99, trend, peak timestamp),
    retaining enough signal for health and incident analysis without raw
    time-series data.

    This function **never raises**: any parsing failure silently returns the
    original ``response`` so the agent can still attempt to process it.

    Args:
        response:   The raw value returned by ``MCPTool.run_async`` for
                    ``get_widget``.  Accepts a JSON string or a parsed dict;
                    any other type is passed through unchanged.
        max_points: When > 0, also include a downsampled ``pointlist`` of at
                    most this many points (first, last, and peak always kept).
                    Defaults to ``0`` (aggregates only).

    Returns:
        A compacted JSON string (when input was a string) or dict (when input
        was already parsed), or the original ``response`` on any error.

    """
    try:
        data, was_string = _parse_response(response)
        if not isinstance(data, dict):
            return response

        data = _normalize_widget_payload(data)

        structured = data.get("structuredContent")
        if (
            isinstance(structured, dict)
            and isinstance(structured.get("widget_definition"), dict)
            and isinstance(structured.get("widget_response"), dict)
        ):
            compacted = _compact_structured_widget_content(structured, max_points)
            return json.dumps(compacted) if was_string else compacted

        if isinstance(data.get("widget_definition"), dict) and isinstance(
            data.get("widget_response"), dict
        ):
            compacted = _compact_structured_widget_content(data, max_points)
            return json.dumps(compacted) if was_string else compacted

        if isinstance(data.get("queries"), dict):
            compacted = _compact_widget_response(data, max_points)
            return json.dumps(compacted) if was_string else compacted

        if isinstance(data.get("request_results"), list) and isinstance(
            data.get("widget_definition"), dict
        ):
            normalised = _normalise_request_results_envelope(data)
            compacted = _compact_structured_widget_content(normalised, max_points)
            return json.dumps(compacted) if was_string else compacted

        return response
    except Exception:  # noqa: BLE001
        logger.debug(
            "datadog_compaction: failed to compact 'get_widget' response; "
            "passing through.",
        )
        return response


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _parse_response(response: Any) -> tuple[Any, bool]:
    """Return ``(parsed_data, was_string)`` from a raw MCP tool response.

    ``was_string`` is ``True`` when the original value was a JSON string so
    the caller can re-serialise the compacted result back to a string.

    Returns ``(None, False)`` when the response cannot be interpreted as
    JSON-structured Datadog data.
    """
    if isinstance(response, str):
        try:
            return json.loads(response), True
        except json.JSONDecodeError:
            return None, False
    if isinstance(response, dict | list):
        return response, False
    return None, False


def _normalize_widget_payload(data: dict[str, Any]) -> dict[str, Any]:
    """Unwrap MCP/ADK envelopes so widget compaction sees the real payload."""
    if _has_compactable_widget_shape(data):
        return data

    inner = _extract_text_payload(data)
    if isinstance(inner, dict):
        if _has_compactable_widget_shape(inner):
            return inner
        nested = inner.get("structuredContent")
        if isinstance(nested, dict) and _has_compactable_widget_shape(nested):
            return nested

    return data


def _has_compactable_widget_shape(data: dict[str, Any]) -> bool:
    """Return True when *data* already contains widget data we can compact."""
    structured = data.get("structuredContent")
    if isinstance(structured, dict) and isinstance(
        structured.get("widget_definition"), dict
    ):
        return True
    if isinstance(data.get("widget_definition"), dict) and (
        isinstance(data.get("widget_response"), dict)
        or isinstance(data.get("request_results"), list)
    ):
        return True
    if isinstance(data.get("queries"), dict):
        return True
    return False


def _extract_text_payload(envelope: dict[str, Any]) -> Any:
    """Extract the real JSON payload from an ADK ``CallToolResult`` envelope.

    ADK's ``McpTool`` returns ``response.model_dump(exclude_none=True)``, so a
    tool result reaches the compaction layer as
    ``{"content": [{"type": "text", "text": "<json>"}], ...}`` (with
    ``structuredContent`` omitted when the server did not set it, as is the
    case for ``get_datadog_dashboard``).  This returns the parsed payload from
    ``structuredContent`` when present, otherwise from the concatenated
    ``content[].text`` parts.  Returns ``None`` when no JSON payload can be
    recovered.
    """
    structured = envelope.get("structuredContent")
    if isinstance(structured, dict) and structured:
        return structured

    content = envelope.get("content")
    if isinstance(content, list):
        texts = [
            part.get("text")
            for part in content
            if isinstance(part, dict)
            and part.get("type") == "text"
            and isinstance(part.get("text"), str)
        ]
        joined = "".join(texts)
        if joined:
            try:
                return json.loads(joined)
            except json.JSONDecodeError:
                return None
    return None


def _percentile(sorted_values: list[float], pct: float) -> float:
    """Return the ``pct``-th percentile of a sorted list using nearest-rank.

    Args:
        sorted_values: A list of floats sorted in ascending order.
        pct:           Percentile in [0, 100].

    Returns:
        The percentile value, or 0.0 when the list is empty.

    """
    if not sorted_values:
        return 0.0
    index = max(0, math.ceil(pct / 100 * len(sorted_values)) - 1)
    return sorted_values[index]


def _ms_to_iso(timestamp_ms: float) -> str:
    """Convert a millisecond-epoch timestamp to an ISO-8601 UTC string."""
    try:
        return datetime.fromtimestamp(timestamp_ms / 1000.0, tz=UTC).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
    except (OSError, OverflowError, ValueError):
        try:
            return str(int(timestamp_ms))
        except (OverflowError, ValueError):
            return "invalid_timestamp"


def _metric_trend(first_half_avg: float, second_half_avg: float) -> str:
    """Classify week-over-week trend from two half-window averages.

    Returns one of ``"improving"``, ``"stable"``, or ``"degrading"``.
    Uses ±10% as the threshold to avoid noise-driven misclassification.
    """
    if first_half_avg == 0:
        return "stable"
    ratio = second_half_avg / first_half_avg
    if ratio < 0.9:
        return "improving"
    if ratio > 1.1:
        return "degrading"
    return "stable"


def _log_trend(first_half_count: int, second_half_count: int, total: int) -> str:
    """Classify a log signature's trend from two half-window counts.

    Returns one of ``"once"``, ``"recurring"``, or ``"accelerating"``.
    """
    if total == 1:
        return "once"
    if first_half_count == 0:
        return "accelerating"
    ratio = second_half_count / first_half_count
    if ratio > 1.5:
        return "accelerating"
    return "recurring"


def _downsample_points(
    points_by_time: list[list[float]],
    max_points: int,
    peak_index: int,
) -> list[list[float]]:
    """Return at most ``max_points`` raw points, preserving shape and the peak.

    Uses evenly spaced (linspace-style) index sampling across the
    time-ordered series so the first and last points are always included, then
    snaps the nearest sampled index to ``peak_index`` so the worst spike is
    never lost.  The original point objects are returned unchanged (same
    ``[timestamp_ms, value]`` format Datadog emitted) — only the count is
    reduced.

    Args:
        points_by_time: Valid points sorted ascending by timestamp.
        max_points:     Maximum number of points to keep (must be > 0).
        peak_index:     Index (into ``points_by_time``) of the maximum value.

    Returns:
        A list of original point objects with length <= ``max_points``.

    """
    total = len(points_by_time)
    if max_points <= 0 or total == 0:
        return []
    if total <= max_points:
        return points_by_time
    if max_points == 1:
        return [points_by_time[peak_index]]

    # Evenly spaced indices across [0, total-1]; inherently includes endpoints.
    raw_indices = [round(i * (total - 1) / (max_points - 1)) for i in range(max_points)]
    indices = sorted(set(raw_indices))

    # Guarantee the peak is represented: snap the nearest sampled index to it.
    if peak_index not in indices:
        nearest = min(indices, key=lambda idx: abs(idx - peak_index))
        indices = sorted(set(indices) - {nearest} | {peak_index})

    return [points_by_time[i] for i in indices]


# ---------------------------------------------------------------------------
# Per-tool compactors
# ---------------------------------------------------------------------------


def _compact_metric_response(
    data: Any, *, max_points: int = DEFAULT_METRIC_MAX_POINTS
) -> Any:
    """Compact a ``get_datadog_metric`` response to statistical aggregates.

    Extracts avg, min, max (with timestamp), p50/p95/p99, and trend from the
    ``series[].pointlist`` arrays.

    When ``max_points`` is ``0`` (default) the raw point data is dropped
    entirely.  When ``max_points`` is positive, a downsampled ``pointlist`` of
    at most that many raw points is also returned (first, last, and peak always
    retained) so the agent can inspect the actual time-series shape without the
    full payload.

    Expected input shape (Datadog Metrics Query API v1)::

        {
          "series": [
            {
              "metric": "trace.web.request",
              "scope": "service:orders-api",
              "pointlist": [[<timestamp_ms>, <value>], ...],
              "aggr": "avg",
              ...
            }
          ],
          ...
        }

    Returns the original data unchanged when ``series`` is absent or empty.
    """
    if not isinstance(data, dict):
        return data

    series = data.get("series")
    if not series:
        return data

    compacted_series = []
    for s in series:
        if not isinstance(s, dict):
            compacted_series.append(s)
            continue

        pointlist: list[list[float]] = s.get("pointlist") or []
        # Filter out null/None values that Datadog occasionally emits for
        # gaps in the time series.
        valid_points = [p for p in pointlist if p and p[1] is not None]

        if not valid_points:
            empty_series: dict[str, Any] = {
                "metric": s.get("metric"),
                "scope": s.get("scope"),
                "aggr": s.get("aggr"),
                "aggregates": None,
                "trend": "stable",
                "data_points_sampled": 0,
            }
            if max_points > 0:
                empty_series["pointlist"] = []
                empty_series["points_returned"] = 0
            compacted_series.append(empty_series)
            continue

        values = sorted(p[1] for p in valid_points)
        total = len(valid_points)
        avg_val = sum(values) / total
        max_val = values[-1]
        min_val = values[0]
        max_ts_ms = max(p[0] for p in valid_points if p[1] == max_val)

        # Split into two halves for trend detection.
        sorted_by_time = sorted(valid_points, key=lambda p: p[0])
        mid = total // 2
        first_half_avg = (
            sum(p[1] for p in sorted_by_time[:mid]) / mid if mid > 0 else avg_val
        )
        second_half_avg = (
            sum(p[1] for p in sorted_by_time[mid:]) / (total - mid)
            if total - mid > 0
            else avg_val
        )

        series_entry: dict[str, Any] = {
            "metric": s.get("metric"),
            "scope": s.get("scope"),
            "aggr": s.get("aggr"),
            "aggregates": {
                "avg": round(avg_val, 4),
                "min": round(min_val, 4),
                "max": round(max_val, 4),
                "max_timestamp": _ms_to_iso(max_ts_ms),
                "p50": round(_percentile(values, 50), 4),
                "p95": round(_percentile(values, 95), 4),
                "p99": round(_percentile(values, 99), 4),
            },
            "trend": _metric_trend(first_half_avg, second_half_avg),
            "data_points_sampled": total,
        }

        if max_points > 0:
            peak_index = max(range(total), key=lambda i: sorted_by_time[i][1])
            sampled = _downsample_points(sorted_by_time, max_points, peak_index)
            series_entry["pointlist"] = sampled
            series_entry["points_returned"] = len(sampled)

        compacted_series.append(series_entry)

    result = {k: v for k, v in data.items() if k != "series"}
    result["series"] = compacted_series
    return result


def _normalise_log_signature(message: str) -> str:
    """Return a normalised signature for a log message.

    Strips leading/trailing whitespace and truncates long messages so that
    minor variations (e.g. different UUIDs in the same error template) are
    grouped under the same signature.  A 200-character cap keeps signatures
    readable.

    In practice, Datadog log messages from the same error path share a common
    prefix; truncating is sufficient for grouping without full regex extraction.
    """
    sig = (message or "").strip()
    if len(sig) > 200:
        sig = sig[:200]
    return sig


def _compact_logs_response(data: Any, *, top_k: int = DEFAULT_LOG_TOP_K) -> Any:
    """Compact a ``search_datadog_logs`` response to top error signature groups.

    Groups log entries by normalised message signature, counts occurrences,
    tracks first/last seen timestamps, computes percentage of total, and
    classifies each signature's trend.  Returns only the top ``top_k`` groups
    ranked by count (default: :data:`DEFAULT_LOG_TOP_K`).

    Expected input shape (Datadog Logs Search API v2)::

        {
          "data": [
            {
              "id": "...",
              "attributes": {
                "message": "ERROR: connection timeout",
                "timestamp": "2026-05-22T08:14:00.000Z",
                ...
              }
            }
          ],
          "meta": {...}
        }

    Returns the original data unchanged when ``data`` is absent or not a list.
    """
    if not isinstance(data, dict):
        return data

    entries = data.get("data")
    if not isinstance(entries, list):
        return data

    total_count = len(entries)
    if total_count == 0:
        return {"total_count": 0, "top_error_signatures": []}

    # Per-signature accumulators.
    sig_counts: dict[str, int] = defaultdict(int)
    sig_first_seen: dict[str, str] = {}
    sig_last_seen: dict[str, str] = {}
    sig_first_half: dict[str, int] = defaultdict(int)
    sig_second_half: dict[str, int] = defaultdict(int)

    # Determine the time midpoint for trend classification.
    timestamps = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        ts = _extract_log_timestamp(entry)
        if ts:
            timestamps.append(ts)

    midpoint: str | None = None
    if len(timestamps) >= 2:
        sorted_ts = sorted(timestamps)
        midpoint = sorted_ts[len(sorted_ts) // 2]

    for entry in entries:
        if not isinstance(entry, dict):
            continue
        attributes = entry.get("attributes") or {}
        if not isinstance(attributes, dict):
            continue

        message = attributes.get("message") or ""
        sig = _normalise_log_signature(message)
        ts = _extract_log_timestamp(entry)

        sig_counts[sig] += 1

        if ts:
            if sig not in sig_first_seen or ts < sig_first_seen[sig]:
                sig_first_seen[sig] = ts
            if sig not in sig_last_seen or ts > sig_last_seen[sig]:
                sig_last_seen[sig] = ts
            if midpoint and ts <= midpoint:
                sig_first_half[sig] += 1
            else:
                sig_second_half[sig] += 1
        else:
            sig_first_half[sig] += 1

    top_sigs = sorted(sig_counts.items(), key=lambda x: x[1], reverse=True)[:top_k]

    result_entries = []
    for sig, count in top_sigs:
        pct = round(count / total_count * 100, 2) if total_count > 0 else 0.0
        trend = _log_trend(sig_first_half[sig], sig_second_half[sig], count)
        result_entries.append(
            {
                "signature": sig,
                "count": count,
                "pct_of_total": pct,
                "first_seen": sig_first_seen.get(sig),
                "last_seen": sig_last_seen.get(sig),
                "trend": trend,
            }
        )

    return {
        "total_count": total_count,
        "top_error_signatures": result_entries,
    }


def _extract_log_timestamp(entry: dict[str, Any]) -> str | None:
    """Return the ISO-8601 timestamp from a log entry, or None."""
    attributes = entry.get("attributes") or {}
    if not isinstance(attributes, dict):
        return None
    ts = attributes.get("timestamp") or attributes.get("date")
    return str(ts).strip() if ts else None


# Keys retained from each monitor object in the health-relevant summary.
# Everything else (creator, message templates, notification channels, options,
# restricted_roles, tags, etc.) is dropped.
_MONITOR_KEEP_KEYS = frozenset(
    {
        "name",
        "overall_state",
        "overall_state_modified",
        "query",
        "thresholds",
    }
)


def _compact_monitors_response(data: Any) -> Any:
    """Compact a ``search_datadog_monitors`` response to health-relevant fields.

    Strips notification settings, creator info, message templates, tags, and
    other fields irrelevant to health analysis.  Promotes ``thresholds`` from
    ``options.thresholds`` when it is not present at the top level.

    Expected input shape (Datadog Monitors API — list of monitor objects)::

        [
          {
            "id": 12345,
            "name": "orders-api error rate high",
            "overall_state": "Alert",
            "overall_state_modified": "2026-05-26T10:45:00+00:00",
            "query": "avg(last_5m):...",
            "options": {
              "thresholds": {"critical": 5.0, "warning": 2.0}
            },
            "message": "...",   ← dropped
            "creator": {...},   ← dropped
            ...
          }
        ]

    Returns the original data unchanged when it is not a list.
    """
    if isinstance(data, dict) and "monitors" in data:
        monitors = data["monitors"]
        if isinstance(monitors, list):
            return _compact_monitors_list(monitors)
        return data

    if isinstance(data, list):
        return _compact_monitors_list(data)

    return data


def _compact_monitors_list(monitors: list[Any]) -> list[dict[str, Any]]:
    compacted = []
    for monitor in monitors:
        if not isinstance(monitor, dict):
            compacted.append(monitor)
            continue

        slim: dict[str, Any] = {
            k: v for k, v in monitor.items() if k in _MONITOR_KEEP_KEYS
        }

        # Promote thresholds from options when not already at the top level.
        if "thresholds" not in slim:
            options = monitor.get("options") or {}
            if isinstance(options, dict) and "thresholds" in options:
                slim["thresholds"] = options["thresholds"]

        compacted.append(slim)
    return compacted
