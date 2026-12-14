---
name: datadog-dashboard-guide
description: >
  Datadog dashboard tool workflow.
  Covers search_datadog_dashboards, get_datadog_dashboard,
  and get_dashboard_widget — when to use each tool and the
  mandatory 3-step chaining sequence.
  Read this BEFORE calling any of these three tools.
  Do NOT use for log/event/metric queries — use datadog-query-guide instead.
  For known dashboards, load the matching domain dashboard skill or check
  datasource-skill first, then follow this guide for tool steps only.
---

# Datadog Dashboard Guide

## Skill layers (read in this order)

| Layer | Skill | Responsibility |
|---|---|---|
| 1 — Domain reference | Domain dashboard skill (from `datasource-skill` or `list_skills`) | Dashboard ID, tab layout, widget title mapping |
| 2 — Tool workflow | **This skill** (`datadog-dashboard-guide`) | How to chain `get_datadog_dashboard` → `get_dashboard_widget` |
| 3 — Investigation playbook | e.g. `traffic-health`, `traffic-incident` | Step-by-step analysis — points to layer 1 via `datasource-skill` |

Playbook skills must **not** duplicate dashboard IDs or widget mappings. Those
live only in the domain dashboard skills (layer 1).

---

## When to read this skill

Read this skill **immediately before** calling `search_datadog_dashboards`,
`get_datadog_dashboard`, or `get_dashboard_widget`. Apply the guidance below
for the entire current investigation turn.

If your playbook or `datasource-skill` names a domain dashboard skill, load
that skill first for the dashboard ID and widget mapping, then use this guide
for the tool steps.

---

## Tool overview

| Tool | Purpose |
|------|---------|
| `search_datadog_dashboards` | Find dashboards by name or keyword. Returns a list of matching dashboards with their IDs and titles. |
| `get_datadog_dashboard` | Fetch the **widget index** for a dashboard — widget IDs, types, and titles only. No metric queries are included. |
| `get_dashboard_widget` | Fetch **live metric data** for a single widget. Resolves the widget definition server-side from `dashboard_id` + `widget_id`. |

---

## Mandatory 3-step workflow

**ALL three steps are required.** You MUST NOT skip or reorder any step.

```
Step 1 — Find the dashboard
  search_datadog_dashboards(query="<name or keyword>")
  → list of { id, title } matches
  Skip this step when a domain dashboard skill already provides the ID.

Step 2 — Get the widget index
  get_datadog_dashboard(dashboard_id="<id from step 1 or domain skill>")
  → compact index; each leaf widget has ONLY: id, type, title
    ⚠ The index does NOT contain metric queries (requests).
    ⚠ You CANNOT answer from titles alone — complete step 3.

Step 3 — Get live metric data
  get_dashboard_widget(
      dashboard_id="<id from step 1 or domain skill>",
      widget_id=<integer leaf id from step 2>,
      from_ts="<Unix epoch seconds as string>",
      to_ts="<Unix epoch seconds as string>"
  )
  → compacted live stats for that widget
```

### Hard rules — violation causes incorrect results

- **NEVER answer from widget titles alone** — always complete step 3.
- **NEVER use a group widget's `id` with `get_dashboard_widget`** — only leaf
  widget IDs are valid.
- **NEVER construct or guess a `widget_definition` yourself** — use
  `get_dashboard_widget` which resolves it server-side.
- **NEVER fabricate a metric query and NEVER ask the user to run a query.**
  `get_dashboard_widget` is fully autonomous: it resolves the widget definition,
  substitutes all Datadog template variables (`$env`, `$service`, etc.)
  with their dashboard defaults, and executes the query server-side.
  Simply call the tool — you do not need to inspect or rewrite the query.
- **Always quote `time_window` and `query` from the response.** This confirms
  the data is live and lets the reader verify the time range.
- `from_ts` / `to_ts` must be Unix epoch seconds passed as **strings**.

---

## get_datadog_dashboard response format

`get_datadog_dashboard` returns a **compacted widget index**, not the full
raw dashboard JSON. The compacted format is:

```json
{
  "dashboard_id": "<id>",
  "title": "<dashboard name>",
  "widgets": [
    {
      "id": 1,
      "type": "group",
      "title": "Tab Name",
      "widgets": [
        {"id": 10, "type": "timeseries", "title": "Metric Widget A"},
        {"id": 11, "type": "query_value", "title": "Metric Widget B"}
      ]
    },
    {"id": 99, "type": "timeseries", "title": "Standalone Widget"}
  ]
}
```

Key rules for reading this response:

- **Top-level `widgets`** — each entry has `id`, `type`, and `title` only.
  There are **no `requests` or metric queries** in this output.
- **Group widgets** (`"type": "group"`) represent dashboard tabs or sections.
  Their child widgets are in the nested `widgets` list. The group's own `id`
  is **not** usable with `get_dashboard_widget`.
- **Leaf widget IDs** — the `id` integer on non-group entries is the value
  to pass to `get_dashboard_widget`. Read it from `widgets[].id` for
  top-level leaves, or from `widgets[].widgets[].id` for children inside a group.

---

## get_dashboard_widget response format

`get_dashboard_widget` returns a **compacted stats summary**, not raw time-series
points. The pointlist arrays from the Datadog API are replaced with
statistical aggregates per series so the payload stays within context budget.

```json
{
  "dashboard_id": "<id>",
  "widget_id": 1234567890123456,
  "widget_title": "CPU Utilization",
  "widget_type": "timeseries",
  "time_window": {
    "from": "2026-06-07T11:39:47Z",
    "to": "2026-06-07T12:39:47Z"
  },
  "queries": [
    {
      "query": "avg:gcp.cloudsql.database.cpu.utilization{...} by {database_id}",
      "group_by": ["database_id"],
      "series": [
        {
          "label": "example-project:example-db-prod",
          "metric": "gcp.cloudsql.database.cpu.utilization",
          "aggr": "avg",
          "data_points_sampled": 55,
          "stats": {
            "avg": 0.0700, "min": 0.0541, "max": 0.0937,
            "max_at": "2026-06-07T12:32:00Z",
            "p50": 0.0690, "p95": 0.0867, "p99": 0.0919,
            "trend": "stable"
          }
        }
      ]
    }
  ]
}
```

Key rules for reading this response:

- **`queries`** is a list (one entry per metric query the widget contains).
- **`series`** — one entry per group-by dimension value (e.g. one per
  Cloud SQL instance when grouped by `database_id`).
- **`label`** — the group-by tag value. Use it to identify which instance
  or service each series belongs to.
- **`stats.trend`** — `"improving"`, `"stable"`, or `"degrading"` based on
  comparing the first and second halves of the time window.
- **`stats.max_at`** — ISO-8601 UTC timestamp of the peak value. Quote it
  verbatim in investigation reports.
- **`stats` is `null`** when the widget returned no data for that series
  (gap in the time window or the resource does not exist).
- **An empty `series` list — one diagnostic retry before reporting empty.**
  When `series` is `[]` and you expected data:
  1. Check the returned `time_window`: if the year is not the current year,
     your timestamps are wrong — recompute from `get_current_date()` epoch
     fields and retry.
  2. If the year is correct, retry with a wider window (e.g. 24 h instead of
     1 h).
  3. If still empty after one retry, report "no data in the time window",
     quoting the `query` and `time_window` from the response. Do not fall back
     to a hand-written query or ask the user to construct one.

---

## Time window for get_dashboard_widget

Always pass an explicit time window. `from_ts` / `to_ts` are Unix epoch
**seconds** passed as strings.

**NEVER hand-convert a date string to an epoch** — that is error-prone and has
produced windows a full year in the past (e.g. 2025 instead of 2026), which
makes widgets return empty `series`. Instead call `get_current_date()` and use
its epoch fields directly:

- `to_ts` = `str(epoch_seconds)` (from `get_current_date`)
- `from_ts` = `str(epoch_seconds_1h_ago)` for a 1-hour window, or
  `str(epoch_seconds_24h_ago)` / `str(epoch_seconds_72h_ago)` for 24 h / 72 h windows.
  Pass epoch fields as **strings** to `get_dashboard_widget`.

After fetching, sanity-check the returned `time_window` in the response: if the
year does not match today's year from `get_current_date`, your timestamps are
wrong — recompute from `epoch_seconds` and retry before falling back to any
other tool. Document the actual window used in the Evidence section of the report.

---

## Guardrails

- **Do not guess dashboard IDs.** Use the domain dashboard skill named in your playbook or `datasource-skill`, or find the ID via `search_datadog_dashboards`.
- **Do not guess widget IDs.** Always retrieve them from `get_datadog_dashboard`.
- **Do not call `get_dashboard_widget` on a group widget ID** — it will fail.
  Only leaf widget IDs (those without a nested `widgets` list) are valid.
- A `403` response means the application key lacks the `dashboards_read`
  scope. Report the limitation and stop pursuing that line of enquiry.
- A `404` response means the dashboard ID does not exist in the configured
  Datadog organisation. Verify the ID via `search_datadog_dashboards`.
- Dashboard data is **read-only** — these tools cannot modify dashboards or
  widget configurations.

---

## If dashboard tools are unavailable

State the limitation plainly (e.g., "Datadog dashboard tools are unavailable;
dashboard metrics could not be retrieved") and stop pursuing that line of
enquiry. Do **not** substitute training-knowledge estimates for live widget
data.
