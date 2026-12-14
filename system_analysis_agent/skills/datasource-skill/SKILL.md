---
name: datasource-skill
description: >-
  Single source of truth for Datadog service filters, dashboard IDs, and KB
  tool names for every specialist in the system_analysis_agent. Each agent
  must look up its own section here to identify which Datadog service tag is
  pre-injected, which dashboard (if any) applies, and which KB tools are
  available. Used by the incident and health skills to avoid duplicating
  data-source information.
---

# Data Source Registry

Find your agent's section below. Use the Datadog service filter, dashboard, and KB tools listed to scope all queries and knowledge-base lookups. You do not need to add the service filter manually to Datadog queries — it is already injected — but reference this section to understand the scope and to confirm which KB tools are callable.

> **Configuration note for operators:** this file ships with placeholders. Replace
> `<your-…-dashboard-id>` values with the Datadog dashboard IDs your team uses
> (format `abc-123-xyz`), and set the service filters via the settings named in
> each section. Leave a dashboard as "none" if you do not have one.

For dashboard widget data: take the dashboard ID from your section below, then load `datadog-dashboard-guide` for the tool workflow (`get_datadog_dashboard` → `get_dashboard_widget`). Do **not** call `search_datadog_dashboards` when an ID is configured here.

---

## Shared — BigQuery (read-only warehouse)

Available to the Datadog-backed system analysts when BigQuery is configured.
Use when the investigation benefits from warehouse data: row counts,
historical aggregates, schema verification, or correlating analytics tables
with live Datadog symptoms.

Every tool requires an explicit `dataset_id`. Call `list_bigquery_datasets()`
first when the dataset is unknown.

| Tool | Purpose |
|------|---------|
| `list_bigquery_datasets()` | Discover datasets in the configured BigQuery project |
| `list_bigquery_tables(dataset_id)` | List tables and row counts in a dataset |
| `get_bigquery_table_schema(table_name, dataset_id)` | Full column schema before writing SQL |
| `check_bigquery_column(table_name, column_name, dataset_id)` | Quick column existence/type check |
| `run_bigquery_query(sql, dataset_id, max_rows?, dry_run?)` | Read-only SELECT / EXPLAIN / WITH…SELECT |

**Guardrails:** Never guess column names — inspect schema first. Always use
`LIMIT` and avoid `SELECT *`. Use `dry_run=True` on unfamiliar tables. Write
and DDL statements are blocked. PII in result rows is redacted automatically.

Do **not** confuse BigQuery with the application database — use the database
schema KB tools for DDL/SQL files; use BigQuery only when the user names a
BigQuery dataset/table or asks about the analytics warehouse.

---

## Shared — Infrastructure dashboard (optional)

Use when the investigation involves pod health, OOMKills, pod restarts,
managed-database overload, cache memory pressure, node capacity, autoscaler
ceilings, or namespace CPU/memory rankings — regardless of which specialist you are.

**Dashboard ID:** `<your-infrastructure-dashboard-id>` (configure here; "none" if not available).

**When to use instead of your own dashboard:** Keep your service-scoped logs and
metrics for application behaviour. Switch to the infrastructure dashboard when
symptoms point to the underlying platform (pod restarts, database connection
exhaustion, cache memory pressure, cluster at capacity). If no infrastructure
dashboard is configured, use `get_datadog_metric` with the relevant
`kubernetes.*` / cloud-provider metrics instead.

---

## Shared — Service dependency graph

Available to agents built with `include_service_dependency_graph=True`.

| Tool | Purpose |
|------|---------|
| `service_dependency_stats()` | Verify the graph is populated |
| `service_dependency_find(calling_service?, depends_on_service?)` | Look up edges between services |
| `service_dependency_get_dependencies(calling_service)` | What a service calls |
| `service_dependency_get_dependents(depends_on_service)` | Who calls a service (blast radius) |

---

## Traffic System Analyst

**Datadog service filter (pre-injected):** the value of `TRAFFIC_INCIDENT_ANALYST_DATADOG_SERVICE` (your edge/CDN log service, e.g. `service:your-edge-logs`).

**Dashboard ID:** `<your-edge-gateway-dashboard-id>` — request success/error rates, latency percentiles, top endpoints by traffic and error count, cache hit ratios. Configure here or set to "none".

**KB tools:** none — no code KB is configured for this agent. Use Datadog only.

---

## Optional — Code knowledge base (`include_core_kb=True`)

If you add a specialist with `include_core_kb=True`, it receives these tools,
backed by the Supabase table in `CORE_INCIDENT_KB_SUPABASE_TABLE` and the
branches in `CORE_INCIDENT_KB_BRANCHES`:

| Tool | Purpose |
|------|---------|
| `core_kb_stats()` | Verify the index is populated; shows per-branch row counts |
| `core_kb_search(query, branch?, limit)` | Full-text search across indexed workflow/source files |
| `core_kb_list_workflows(branch?)` | List all indexed workflow names |
| `core_kb_get_file(file_path, branch?)` | Fetch the full content of a specific file |

---

## Adding a new specialist

When you add a service-specific analyst, append a section here with:

1. The settings key holding its Datadog service filter.
2. Its dashboard ID (or "none").
3. The KB tools it carries (or "none").
