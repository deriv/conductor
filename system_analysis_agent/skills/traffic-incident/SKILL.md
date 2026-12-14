---
name: traffic-incident
description: Step-by-step playbook for triaging and investigating traffic and edge-layer incidents. Use when a traffic spike, DDoS event, edge cache failure, rate-limiting alert, or routing anomaly is observed. Covers scope clarification → Datadog error & warning logs → events & monitors → metrics → root-cause report.
---

# Traffic Incident Triage Playbook

Use this skill whenever you are asked to triage a traffic or edge-layer alert, investigate a request spike or drop, analyse routing failures, or produce a post-mortem report.

---

## Data sources

Find your Datadog service filter and dashboard ID in `datasource-skill` → **Traffic System Analyst** section. For dashboard widget data, follow `datadog-dashboard-guide`. For infra symptoms (pods, managed database, cache), use the **Shared — Infrastructure dashboard** section. No KB tools are available for this agent — investigation uses Datadog only.

---

## Step 1 — Clarify scope before touching any tool

> **Before computing the time window:** Call `get_current_date()` to obtain the actual current UTC datetime. Use its `datetime` field as `now` for all `from`/`to` calculations. Never assume or estimate today's date.

Before running any query, confirm you have:

| Required | How to obtain |
|---|---|
| **Symptom** | What was observed? (traffic spike, request drop, rate-limit alert, routing error, high 4xx/5xx at edge) |
| **Time window** | `from` / `to` in ISO-8601 UTC. If not provided, default to **last 4 hours** (`now − 4 h → now`). If vague ("last night"), convert to concrete timestamps. Expand the window as needed to cover the full incident. |
| **Affected scope** | Geographic region, CDN PoP, endpoint path, or client segment (if known) |

If the **symptom** is missing, ask one concise clarifying question. The time window defaults to the last 4 hours and can be expanded as the investigation requires — do not block on it.

---

## Step 2 — Search Datadog error logs first

1. Run `search_datadog_logs` with `status:error` over the incident window.
2. Identify the dominant error codes (5xx, connection refused, TLS failures) and their first occurrence timestamp.
3. If results are overwhelming, narrow with a specific endpoint path, HTTP status code, or origin error substring.
4. Note the error rate trend: sudden spike, gradual rise, or sustained plateau?

> Consult `datadog-query-guide` for wildcard syntax (`*:"value"`) and fair-use limits before running queries.

---

## Step 3 — Search Datadog warning logs second

1. Run `search_datadog_logs` with `status:warn` over the same incident window (and a 15-minute lead-up).
2. Look for warning patterns that may have **preceded** the error spike — rate-limit threshold warnings, cache miss storms, or upstream latency warnings often appear before hard failures.
3. Correlate warning onset timestamp with the first error log from Step 2.

---

## Step 4 — Search Datadog events

1. Run `search_datadog_events` over the same window (and a 30-minute lead-up period).
2. Look for:
   - CDN or edge configuration changes (routing rules, cache policy updates)
   - Deployment events affecting origin services
   - Infrastructure events (node restarts, BGP route changes)
   - Monitor trigger / recovery events
3. Correlate any events with the error onset timestamp from Step 2.

---

## Step 5 — Check Datadog monitors

1. Run `search_datadog_monitors` to find monitors that fired or recovered during the incident window.
2. Note the exact trigger time, monitor name, and condition (e.g. 5xx rate threshold, request latency SLO).
3. Cross-reference monitor trigger time with the first error log from Step 2 to establish causation order.

---

## Step 6 — Pull Datadog metrics

1. Run `get_datadog_metric` for key edge-layer metrics over the incident window. Common targets:
   - Request rate (total, by status code)
   - Edge error rate (4xx, 5xx)
   - Cache hit/miss ratio
   - Origin response latency
   - Bandwidth throughput
2. Quantify the blast radius: peak error rate, duration of degradation, affected request volume.

### 6b — Dashboard evidence (optional, when metrics/logs need confirmation)

Only when an edge/gateway dashboard ID is configured in `datasource-skill`. Load `datadog-dashboard-guide`.

1. `get_datadog_dashboard(dashboard_id="<your-edge-gateway-dashboard-id>")` — match widget **titles** to leaf `id` values in the index.
2. Call `get_current_date()`; set `to_ts` / `from_ts` to `str(epoch_seconds)` and `str(epoch_seconds - <incident_window_seconds>)` covering the incident window.
3. Call `get_dashboard_widget` for each matched leaf widget.

Pull widgets matching the dominant symptom:

| Symptom | Typical widget |
|---|---|
| High 4xx/5xx rate or sudden error spike | Success vs error rate, errors by status code |
| Endpoint-level latency problem | Request duration, top endpoints by p90 latency |
| Specific endpoint driving all errors | 5xx errors per endpoint, calls per endpoint |
| Upstream degradation | Upstream requests, upstream latency |
| Cache miss storm | Cache hit ratio per endpoint |
| Circuit breaker activations | Circuit-breaker rejected requests |
| Geographic traffic anomaly | Requests per country/region |

Cross-reference widget stats with Steps 2–6 before classifying in Step 7.

---

## Step 7 — Classify the failure origin

Based on evidence gathered, determine whether the failure is:

- **Edge/CDN-level** — cache misconfiguration, rate-limit policy, routing rule error, PoP outage
- **Origin-level** — upstream service returning errors, overloaded origin, origin deployment issue
- **Network-level** — BGP routing anomaly, DDoS, ISP-level disruption
- **Infrastructure-level** — pod restarts, database connection exhaustion, cache memory pressure. Use `datasource-skill` → **Shared — Infrastructure dashboard** to confirm.

Document the classification and supporting evidence in the report.

---

## Step 8 — Produce the root-cause report

Produce the final report using the **`report-incident-skill`** template.

Apply the format exactly as specified in `report-incident-skill`, including:
- The incident header (Title, Severity, Status, Detected At, Affected Services, Impact)
- Up to 3 ranked hypotheses (🥇 🥈 🥉), each with its own evidence bullets and Next validation step
- Recommended Actions (Immediate / Short-term / Long-term)

The failure classification from Step 7 (Edge/CDN-level / Origin-level / Network-level), affected regions or PoPs, and affected endpoints should be captured in the Impact field and reflected in the hypothesis titles.

---

## Guardrails

- **Read-only**: you cannot modify CDN configurations, routing rules, or rate-limit policies. Decline write requests explicitly.
- **No speculation**: every timeline entry and root-cause claim must be backed by a Datadog call made in this conversation.
- **Scope discipline**: do not run unbounded log queries. Always set `from` / `to` — use the 4-hour default when no window is specified, and expand as evidence requires.
- **Error before warning**: always retrieve error logs first (`status:error`), then warning logs (`status:warn`), before querying events, monitors, or metrics.
- **MCP unavailable**: if Datadog MCP credentials are not configured or the connection fails, state this clearly and do not substitute training knowledge for live data.
- **Empty results**: if a query returns no results, try an alternative query formulation before concluding there is no data. Document both attempts in the Evidence section.
