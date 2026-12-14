"""Datadog dashboard helpers for live widget metric retrieval.

The ``get_datadog_dashboard`` MCP tool returns a compacted widget *index* that
keeps the LLM context budget under control (~30 K tokens instead of ~270 K
tokens for the Example-Services dashboard).  The index contains ``id``,
``type``, and ``title`` for every widget but deliberately omits the
``requests`` / ``queries`` fields.

Agents call :func:`get_dashboard_widget` (registered by
:class:`~src.tools.datadog_mcp.DatadogSanitizedMCPToolset`) to fetch live
metric data.  That composite tool resolves the widget definition server-side
and forwards it to the internal MCP ``get_widget`` tool — agents never call
``get_widget`` or ``get_widget_definition`` directly.

Workflow
--------
1. ``get_datadog_dashboard(dashboard_id)``
   → compact index (id / type / title for all widgets)
2. ``get_dashboard_widget(dashboard_id, widget_id, from_ts, to_ts)``
   → compacted live stats for that widget
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from datetime import UTC, datetime
from typing import Any

import httpx
from google.adk.tools.tool_context import ToolContext

from src.logging import get_logger

logger = get_logger(__name__)

_DATADOG_DASHBOARD_BASE_URL = "https://api.datadoghq.com/api/v1/dashboard"

# Keys retained from each query inside a widget requests block.
_QUERY_KEEP = frozenset({"name", "data_source", "query", "aggregator"})
# Keys retained from each formula inside a widget requests block.
_FORMULA_KEEP = frozenset({"formula", "limit"})


def _resolve_template_vars(query: str, template_vars: dict[str, str]) -> str:
    """Substitute Datadog template variable placeholders in a metric query string.

    Dashboard widget queries embed template variable tokens like ``$env`` or
    ``$service``.  Outside the Datadog browser UI these tokens are never
    resolved, so the Metrics Query API treats them as literal tag names and
    returns empty series.

    This function replaces each ``$name`` token with the variable's resolved
    filter fragment:

    * Non-wildcard default (e.g. ``env → "production"``):
      ``$env`` → ``env:production``
    * Wildcard default (``"*"``): the token is dropped together with one
      adjacent separator so the filter remains syntactically valid. Datadog
      widgets join template variables with either commas
      (``{a, $x, $y}``) or boolean operators
      (``{(grp) AND $x AND $y}``); both forms are handled so no dangling
      ``,``/``AND``/``OR`` connector is left behind.
    * A leading comma left by a dropped first token is removed via a
      ``{,foo`` → ``{foo`` cleanup pass.
    * When every token in a filter brace is wildcard, the empty ``{}`` is
      normalised to ``{*}`` (Datadog match-all) so the query parser accepts it.

    Without the boolean-operator handling, dropping wildcard tokens from a
    query like ``{(grp) AND $service AND $host AND $team}`` would
    leave ``{(grp) AND AND AND}``, which Datadog rejects and returns an empty
    series for — silently breaking every rate widget whose template variables
    are AND/OR-joined.

    Args:
        query:         A Datadog metric query string, e.g.
                       ``"count:m{$env,$service}"``.
        template_vars: Mapping of variable name to its resolved filter string
                       (``"prefix:value"``) or ``"*"`` for match-all /
                       drop-this-token semantics.

    Returns:
        The query string with all known template variable tokens substituted.

    """
    for name, resolved in template_vars.items():
        token = re.escape(name)
        if resolved == "*":
            # Drop the token plus exactly one adjacent connector so we never
            # leave a dangling comma or boolean operator behind. Order matters:
            # consume a trailing operator first, then a leading operator, then
            # the comma / bare-token form.
            query = re.sub(
                rf"\${token}\b\s*(?:AND|OR)\s+", "", query, flags=re.IGNORECASE
            )
            query = re.sub(
                rf"\s*(?:AND|OR)\s+\${token}\b", "", query, flags=re.IGNORECASE
            )
            query = re.sub(rf",?\s*\${token}\b", "", query)
        else:
            query = re.sub(rf"\${token}\b", resolved, query)
    # Safety net: strip any connector artifacts left at the filter boundaries
    # or doubled up between surviving terms (e.g. interleaved wildcard drops).
    query = re.sub(r"\{,", "{", query)
    query = re.sub(r"\{\s*(?:AND|OR)\s+", "{", query, flags=re.IGNORECASE)
    query = re.sub(r"\s+(?:AND|OR)\s*\}", "}", query, flags=re.IGNORECASE)
    query = re.sub(
        r"\b(?:AND|OR)(?:\s+(?:AND|OR)\b)+",
        "AND",
        query,
        flags=re.IGNORECASE,
    )
    # An empty scope is invalid in Datadog ("Rule 'scope_or' didn't match");
    # when every tag/template-variable was dropped the scope must become the
    # explicit match-all wildcard, mirroring how the Datadog UI renders it.
    query = re.sub(r"\{\s*\}", "{*}", query)
    return query


def _strip_requests(
    requests: list | dict,
    template_vars: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Return a stripped copy of a widget requests list.

    Keeps only the fields that ``get_widget`` requires:
    * ``response_format`` — ``"scalar"`` or ``"timeseries"``
    * ``queries``         — trimmed to name / data_source / query / aggregator
    * ``formulas``        — trimmed to formula / limit
    * ``q``               — legacy v1 plain metric query string (kept as-is)

    ``text_formats`` is retained — it carries ``replace.with`` display labels
    for raw group values that compaction applies to series ``label`` fields.

    Visual-only fields (``style``, ``display_type``, ``conditional_formats``,
    ``on_right_yaxis``, ``metadata``, …) are dropped.

    When *template_vars* is provided, any ``$name`` placeholders in query
    strings are resolved via :func:`_resolve_template_vars` before the
    stripped definition is returned.
    """
    if isinstance(requests, dict):
        requests = list(requests.values())
    if not isinstance(requests, list):
        return []

    stripped: list[dict[str, Any]] = []
    for req in requests:
        if not isinstance(req, dict):
            continue
        entry: dict[str, Any] = {}

        if "response_format" in req:
            entry["response_format"] = req["response_format"]

        raw_queries = req.get("queries")
        if raw_queries and isinstance(raw_queries, list):
            stripped_queries = []
            for q in raw_queries:
                if not isinstance(q, dict):
                    continue
                q_stripped = {k: v for k, v in q.items() if k in _QUERY_KEEP}
                if template_vars and isinstance(q_stripped.get("query"), str):
                    q_stripped["query"] = _resolve_template_vars(
                        q_stripped["query"], template_vars
                    )
                stripped_queries.append(q_stripped)
            entry["queries"] = stripped_queries

        raw_formulas = req.get("formulas")
        if raw_formulas and isinstance(raw_formulas, list):
            entry["formulas"] = [
                {k: v for k, v in f.items() if k in _FORMULA_KEEP}
                for f in raw_formulas
                if isinstance(f, dict)
            ]

        q_legacy = req.get("q")
        if isinstance(q_legacy, str) and q_legacy:
            entry["q"] = (
                _resolve_template_vars(q_legacy, template_vars)
                if template_vars
                else q_legacy
            )

        text_formats = req.get("text_formats")
        if text_formats:
            entry["text_formats"] = text_formats

        if entry:
            stripped.append(entry)

    return stripped


def _coerce_widget_id(widget_id: int | str) -> int | None:
    """Normalise *widget_id* to an integer for Datadog API lookup."""
    if isinstance(widget_id, bool):
        return None
    if isinstance(widget_id, int):
        return widget_id
    if isinstance(widget_id, str):
        stripped = widget_id.strip()
        if not stripped:
            return None
        try:
            return int(stripped)
        except ValueError:
            return None
    try:
        return int(widget_id)
    except (TypeError, ValueError):
        return None


def _find_widget(
    widgets: list[dict[str, Any]], widget_id: int
) -> dict[str, Any] | None:
    """Recursively search *widgets* for a widget whose id matches *widget_id*.

    Returns the raw Datadog widget object (not the definition sub-key) when
    found, or ``None`` when no widget with that ID exists in the tree.
    """
    for w in widgets:
        if not isinstance(w, dict):
            continue
        raw_id = w.get("id")
        if raw_id == widget_id or (
            isinstance(raw_id, str)
            and raw_id.strip().isdigit()
            and int(raw_id) == widget_id
        ):
            return w
        children = (w.get("definition") or {}).get("widgets")
        if children:
            found = _find_widget(children, widget_id)
            if found is not None:
                return found
    return None


def _widget_definition_from_dashboard(
    data: dict[str, Any],
    dashboard_id: str,
    widget_id: int,
    template_vars: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Extract a stripped widget definition from a parsed dashboard response."""
    raw_widgets: list[dict[str, Any]] = data.get("widgets") or []
    widget = _find_widget(raw_widgets, widget_id)

    if widget is None:
        return {
            "error": f"Widget id {widget_id} not found in dashboard '{dashboard_id}'."
        }

    definition = widget.get("definition") or {}
    w_type = definition.get("type", "unknown")
    raw_requests = definition.get("requests")

    result: dict[str, Any] = {"type": w_type}
    if raw_requests is not None:
        stripped = _strip_requests(raw_requests, template_vars)
        if stripped:
            result["requests"] = stripped

    return result


def resolve_widget_definition(
    dashboard_id: str,
    widget_id: int | str,
    *,
    api_key: str,
    app_key: str,
) -> dict[str, Any]:
    """Fetch the stripped widget definition for one widget from a Datadog dashboard.

    Args:
        dashboard_id: The Datadog dashboard ID, e.g. ``"abc-123-xyz"``.
        widget_id:    Integer leaf widget ID from ``get_datadog_dashboard``.
        api_key:      Datadog API key for the target org.
        app_key:      Datadog application key for the target org.

    Returns:
        A dict with ``type`` and ``requests`` on success, or a single-key
        ``{"error": "..."}`` dict on failure.

    """
    if not api_key or not app_key:
        return {
            "error": "Datadog credentials not configured for dashboard widget lookup.",
        }

    coerced_widget_id = _coerce_widget_id(widget_id)
    if coerced_widget_id is None:
        return {"error": f"Invalid widget_id: {widget_id!r} — must be an integer."}

    url = f"{_DATADOG_DASHBOARD_BASE_URL}/{dashboard_id}"
    headers = {
        "DD-API-KEY": api_key,
        "DD-APPLICATION-KEY": app_key,
        "Content-Type": "application/json",
    }

    try:
        with httpx.Client(timeout=30.0) as client:
            resp = client.get(url, headers=headers)
    except httpx.RequestError as exc:
        logger.warning("resolve_widget_definition: request error: %s", exc)
        return {"error": f"HTTP request failed: {exc}"}

    if resp.status_code == 403:
        return {
            "error": (
                "Datadog API returned 403 Forbidden. "
                "Ensure the application key has 'dashboards_read' scope."
            ),
        }
    if resp.status_code == 404:
        return {"error": f"Dashboard '{dashboard_id}' not found (404)."}
    if resp.status_code != 200:
        return {"error": f"Datadog API returned HTTP {resp.status_code}."}

    try:
        data = resp.json()
    except Exception:
        return {"error": "Failed to parse Datadog API response as JSON."}

    # Build a template-variable substitution map from the dashboard's own defaults.
    # Dashboard widget queries embed tokens like $env or $service; outside the
    # Datadog browser UI these are never resolved, causing the Metrics Query API to
    # return empty series.  We substitute each token with its declared default so
    # get_widget receives a fully-resolved, executable query.
    template_vars: dict[str, str] = {}
    for tv in data.get("template_variables") or []:
        name = tv.get("name")
        prefix = tv.get("prefix") or name
        default = str(tv.get("default") or "*")
        if name:
            template_vars[name] = "*" if default == "*" else f"{prefix}:{default}"

    result = _widget_definition_from_dashboard(
        data, dashboard_id, coerced_widget_id, template_vars
    )
    if "error" not in result:
        logger.info(
            "resolve_widget_definition: resolved widget",
            dashboard_id=dashboard_id,
            widget_id=coerced_widget_id,
            widget_type=result.get("type"),
        )
    return result


def make_get_dashboard_widget(
    *,
    get_widget_run_async: Any,
    api_key: str,
    app_key: str,
) -> Any:
    """Build the agent-facing ``get_dashboard_widget`` composite tool function.

    The returned async callable resolves the widget definition server-side and
    delegates to the wrapped internal MCP ``get_widget`` runner.
    """

    async def get_dashboard_widget(
        dashboard_id: str,
        widget_id: int | str,
        from_ts: str | int | None = None,
        to_ts: str | int | None = None,
        tool_context: ToolContext | None = None,
    ) -> Any:
        """Fetch live compacted metric data for a single dashboard widget.

        Use this tool **after** calling ``get_datadog_dashboard`` to identify the
        correct leaf widget ID.  The server fetches the widget definition,
        resolves all Datadog template variable placeholders (``$env``,
        ``$service``, etc.) automatically, and executes the query — you do
        not need to call ``get_widget`` or construct a query yourself.

        Workflow
        --------
        1. ``get_datadog_dashboard(dashboard_id)``
           → compact index; pick the widget you want and note its ``id``
        2. ``get_dashboard_widget(dashboard_id, widget_id, from_ts, to_ts)``
           → compacted live stats for that widget

        Args:
            dashboard_id: The Datadog dashboard ID, e.g. ``"abc-123-xyz"``.
            widget_id:    Integer ``id`` of a **leaf** widget from the compact
                          dashboard index (not a group widget ID).
            from_ts:      Start of the time window as Unix epoch **seconds**
                          (string or int), e.g. ``"1749358321"``.
                          Defaults to 1 hour before ``to_ts`` when omitted.
                          Use ``get_current_date()`` epoch fields — do not
                          hand-convert date strings.
            to_ts:        End of the time window as Unix epoch **seconds**
                          (string or int), e.g. ``"1749361921"``.
                          Defaults to the current server time when omitted.

        Returns:
            Compacted widget stats (avg/min/max/p95/trend per series), or a
            JSON error object when the dashboard or widget cannot be resolved.

        """
        widget_definition = await asyncio.to_thread(
            resolve_widget_definition,
            dashboard_id,
            widget_id,
            api_key=api_key,
            app_key=app_key,
        )
        if set(widget_definition.keys()) == {"error"}:
            return json.dumps(widget_definition)

        # ------------------------------------------------------------------
        # Resolve and validate timestamps
        # ------------------------------------------------------------------
        now_epoch = int(time.time())
        current_year = datetime.now(tz=UTC).year

        # Default to_ts → now; default from_ts → 1 hour before to_ts.
        if to_ts is None:
            to_epoch = now_epoch
        else:
            to_ts_str = str(to_ts).strip()
            if not to_ts_str.lstrip("-").isdigit():
                return json.dumps(
                    {
                        "error": (
                            "to_ts must be a Unix epoch seconds integer or numeric string "
                            "(use get_current_date() epoch fields — do not hand-convert dates)."
                        ),
                    }
                )
            to_epoch = int(to_ts_str)

        if from_ts is None:
            from_epoch = to_epoch - 3600
        else:
            from_ts_str = str(from_ts).strip()
            if not from_ts_str.lstrip("-").isdigit():
                return json.dumps(
                    {
                        "error": (
                            "from_ts must be a Unix epoch seconds integer or numeric string "
                            "(use get_current_date() epoch fields — do not hand-convert dates)."
                        ),
                    }
                )
            from_epoch = int(from_ts_str)

        # Guard: inverted window
        if from_epoch >= to_epoch:
            return json.dumps(
                {
                    "error": (
                        f"from_ts ({from_epoch}) must be earlier than to_ts ({to_epoch}). "
                        "The time window is inverted — recompute using get_current_date() epoch fields."
                    ),
                }
            )

        # Guard: window ending in the wrong calendar year — most common mistake
        # is hand-converting a date and landing a year in the past.
        to_year = datetime.fromtimestamp(to_epoch, tz=UTC).year
        if to_year < current_year:
            return json.dumps(
                {
                    "error": (
                        f"to_ts resolves to {to_year}, but the current year is {current_year}. "
                        "Your timestamps are likely wrong (a common mistake when hand-converting "
                        "date strings to epoch). Recompute from get_current_date() epoch_seconds "
                        "fields and retry."
                    ),
                    "hint": (
                        "Pass allow_historical=True if you intentionally want data from a prior year."
                    ),
                }
            )

        from_ts_str = str(from_epoch)
        to_ts_str = str(to_epoch)

        logger.info(
            "get_dashboard_widget: executing get_widget",
            dashboard_id=dashboard_id,
            widget_id=widget_id,
            from_ts=from_ts_str,
            to_ts=to_ts_str,
            from_iso=datetime.fromtimestamp(from_epoch, tz=UTC).isoformat(),
            to_iso=datetime.fromtimestamp(to_epoch, tz=UTC).isoformat(),
        )

        # Forward the real ToolContext (injected by FunctionTool) to the
        # internal MCP get_widget call.  ADK's McpTool._run_async_impl calls
        # tool_context.render_ui_widget(...) for tools that advertise an MCP App
        # UI resource (the Datadog widget toolkit does), so passing None here
        # raises ``AttributeError: 'NoneType' object has no attribute
        # 'render_ui_widget'`` and the whole widget fetch fails — which causes
        # the agent to fall back to a fabricated metric query.
        return await get_widget_run_async(
            args={
                "widget_definition": widget_definition,
                "from_ts": from_ts_str,
                "to_ts": to_ts_str,
            },
            tool_context=tool_context,
        )

    return get_dashboard_widget
