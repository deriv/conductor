---
name: traffic-health
description: >-
  Proactive 3-day health analysis playbook for the traffic/edge layer. Use when asked about edge stability, CDN capacity,
  traffic tolerance, rate-limit headroom, or "can the edge survive Nx traffic?".
  NOT for active incidents — use traffic-incident for those. Output uses
  report-health-skill. Data source details are in datasource-skill.
---

# Traffic Health Analysis Playbook

Use this skill when the request is about **proactive reliability assessment** of the edge/CDN layer — not an active incident.

Trigger phrases: "stable enough", "survive 10x traffic", "past 3 days", "health check", "edge capacity", "CDN reliability", "rate-limit headroom", "could the edge scale".

Default time window: **past 3 days** (72 hours). Adjust only if the user specifies a different period.

> **Data source:** Find your Datadog service filter and dashboard ID in `datasource-skill` → **Traffic System Analyst** section. For dashboard widgets, follow `datadog-dashboard-guide`. For infra symptoms, use the **Shared — Infrastructure dashboard** section. No KB tools are available for this agent — analysis is Datadog-only.

> **Report output:** After completing all steps, produce the final report using the template in `report-health-skill`.

---

## Step 0 — Establish the 3-day baseline

Run all four queries before moving forward. They define the "normal" envelope.

### 0a — Monitor history

```
search_datadog_monitors(query="edge")
```

- List all monitors for the edge/CDN layer.
- Note which monitors fired in the past 3 days: name, condition, first-trigger time, last-recovery time.
- Flag any monitor that fired more than twice in 3 days — recurring instability signal.

### 0b — Latency trends (P50 / P95 / P99)

```
get_datadog_metric(metric_name="<edge latency metric>", from=<3d ago>, to=<now>)
```

- Pull P50, P95, and P99 separately. Consult `datadog-query-guide` for exact metric names.
- Is P99 > 3× P50? High variance means tail latency will spike under load.
- Note the worst spike: timestamp and magnitude.

### 0c — Error rate trends

```
get_datadog_metric(metric_name="<edge error rate metric>", from=<3d ago>, to=<now>)
```

- Pull 5xx and 4xx rates separately.
- Baseline error rate (3-day median), peak error rate and timestamp, trend direction.

### 0d — Throughput trends

```
get_datadog_metric(metric_name="<edge request rate metric>", from=<3d ago>, to=<now>)
```

- Identify peak RPS over 3 days and when it occurred.
- Calculate headroom: at peak X RPS, 10x = 10X RPS.

### 0e — Dashboard cross-check (optional)

If an edge/gateway dashboard ID is configured in `datasource-skill`, supplement metric trends with live dashboard widgets when rates, latency, or throughput need visual confirmation:

1. Load `datadog-dashboard-guide`.
2. Call `get_datadog_dashboard(dashboard_id="<your-edge-gateway-dashboard-id>")` — **required** to obtain leaf widget IDs.
3. Call `get_current_date()`; set `to_ts` = `str(epoch_seconds)`, `from_ts` = `str(epoch_seconds_72h_ago)`.
4. For each target widget, call `get_dashboard_widget(dashboard_id, widget_id, from_ts, to_ts)` using the leaf `id` from step 2. Typical signals:
   - **Success vs error rate** — compare to Step 0c error rate trends.
   - **Request duration (P50/P95)** — compare to Step 0b latency trends.
   - **Calls per endpoint** — compare to Step 0d peak RPS and request distribution.
   - **Upstream requests / latency** — flag if an upstream is a bottleneck at current load.
   - **Cache hit ratio** — a falling hit ratio amplifies origin load; flag significant drops.
   - **Circuit-breaker rejections** — any rejections indicate an upstream already at capacity.
5. Note any mismatch between metric trends (0b–0d) and widget stats; cite both in the report.

---

## Step 1 — Error pattern analysis (3-day window)

```
search_datadog_logs(query="status:error", from=<3d ago>, to=<now>)
```

1. Retrieve error logs over the full 3-day window.
2. Group by error type — identify the top recurring error signatures (5xx codes, TLS failures, connection refused, origin timeout).
3. For each top error: frequency, first occurrence, trend (appeared once / recurring / accelerating).
4. Flag any error class appearing in more than 1% of total requests — systemic issue.
5. Follow up with `status:warn` to catch warnings that precede errors under load (rate-limit warnings, cache miss storms, upstream latency warnings).

---

## Step 2 — Capacity extrapolation

There is no KB available for this agent. Skip code-to-metric correlation. Proceed directly to capacity extrapolation using only Datadog data from Steps 0–1.

Using current peak RPS (Step 0d) and error/latency trends:

- At **2x current traffic**: does any monitor approach its threshold? Does P99 latency double?
- At **5x current traffic**: which metric is the first to breach?
- At **10x current traffic**: what is the failure mode (5xx spike, origin overload, rate-limit cascade)?

Anchor every estimate to Steps 0–1. Do not project beyond what the data supports.

### Monitor headroom check

For each monitor from Step 0a:
- Current value vs. alert threshold.
- Flag monitors within 50% of threshold — these fire under moderate load increase.

### First failure point

Identify the single most likely failure point under increased traffic. State:
- **What breaks:** the specific metric or limit.
- **At what multiplier:** e.g. "origin latency SLO breached at ~4x current peak".
- **Failure mode:** 5xx surge / rate-limit cascade / origin overload / BGP routing.
- **Evidence:** cite the metric trend from Step 0.

---

## Step 3 — Produce the report

Output the final report using the **`report-health-skill`** template. Populate every section with evidence from Steps 0–2.

Set **Confidence to Medium** if fewer than 3 of the 4 baseline metrics (0a–0d) returned data.
Set **Confidence to Low** if Datadog was unavailable or returned fewer than 3 days of data.

---

## Guardrails

- **Evidence-only:** every claim in the report must be backed by a tool call made in this session.
- **Read-only:** you cannot modify CDN configurations, routing rules, or rate-limit policies.
- **No KB available:** do not fabricate code-level findings. State "no KB configured for this agent" if asked about source code.
- **Scope discipline:** use the 3-day window by default. Do not run unbounded queries.
- **Datadog unavailable:** if MCP credentials are not configured, state this plainly, set Confidence to Low, and skip Steps 0–1.
