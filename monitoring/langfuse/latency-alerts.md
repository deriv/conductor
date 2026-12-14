# Langfuse — LLM latency & error alerts for Conductor

Native Langfuse **Alerts** (Langfuse Cloud, and self-hosted **v4+**) watch
metrics over the observations our instrumentation already sends
(`src/telemetry.py` → `GoogleADKInstrumentor`), so no Datadog monitors are
needed for LLM latency. Alerts evaluate on a schedule, track
`OK / WARNING / ALERT / NO_DATA` severities, and notify via **Automations**
(Slack, webhook, or GitHub Actions).

Reference: [Langfuse Alerts docs](https://langfuse.com/docs/observability/features/alerts).

## Prerequisites

- Langfuse **v4+** (self-hosted) or any Langfuse Cloud plan. Prod traces go
  to `https://us.cloud.langfuse.com`; the default dev endpoint
  (`https://monitoring-dev.your-org.example.com`) must run v4+ for this to exist there.
  Alert quota on Cloud: 2 (Hobby) / 20 (Core) / 50 (Pro) / 100 (Enterprise);
  self-hosted v4 has no limit.
- One Slack **Automation** (below) before creating the alerts.

## Step 1 — Create the Slack automation (once)

1. In the Langfuse project, go to **Automations → Create Automation**.
2. Event source: **Alert**.
3. Action type: **Slack**, pick the target channel (e.g.
   `#conductor-bot`).
4. Name it (e.g. `slack-conductor-ops`) and **Save**.

(Alternative actions: **Webhook** — HMAC-signed JSON POST to your own
endpoint, see the docs for the payload schema — or **GitHub Actions**
`workflow_dispatch`.)

## Step 2 — Create the alerts

**Alerts → New Alert** for each row below. All use data source
**Observations**; latency values are milliseconds.

| # | Name | Metric | Filters | Warning | Alert | Window |
|---|------|--------|---------|---------|-------|--------|
| 1 | `conductor ADK turn p95 latency high` | `p95 latency` | `environment = production`, `Type = GENERATION` | 15000 | 30000 | 1 hour |
| 2 | `conductor ADK turn avg latency high` | `avg latency` | `environment = production`, `Type = GENERATION` | 8000 | 15000 | 1 hour |
| 3 | `conductor LLM errors spike` | `count` | `environment = production`, `Level = ERROR` | 3 | 10 | 1 hour |
| 4 | `conductor trace pipeline heartbeat` | `count` | `environment = production` | — (see NO_DATA below) | 1 with operator `<` | 1 day |

Rationale:

- **#1 vs #2** mirror the old Datadog pair: p95 catches the slow tail (the
  large-context summarization case), avg catches broad degradation
  (proxy/provider slowdown).
- **#3** replaces the error-count monitor. Adjust the threshold to baseline
  after a week.
- **#4** is a dead-man's switch: it fires when observation *volume*
  collapses. For stronger coverage, set its **No-data handling** to
  *Notify after sustained NO_DATA* — that is the Langfuse-side equivalent
  of the old "Langfuse telemetry disabled" monitor, since Langfuse cannot
  alert on its own ingestion failing while data still appears "absent".

For each alert:

1. Set **Operator** `>`, the thresholds, and the **Window** from the table
   (for #4 use operator `<` with alert threshold 1, i.e. "no traces").
2. Optional: **No-data handling** — *Treat missing data as 0* is the
   default; use *Notify after sustained NO_DATA* for #4.
3. Optional: **Renotify** — leave `Off` unless you want repeat pages while
   the breach persists.
4. In the **notifications** section, select the `slack-conductor-ops`
   automation.
5. Name and **Save** — the alert is ACTIVE immediately.

Notifications fire on severity transitions (`OK → WARNING/ALERT` and on
recovery), so a flapping metric will page both ways; add Renotify only if
you want repeats during a sustained breach.

## Caveats

- **Keep filters minimal.** A known Langfuse issue
  ([langfuse/langfuse#16630](https://github.com/langfuse/langfuse/issues/16630))
  reports that filters beyond `environment` (Type, Observation Name, Model)
  can be ignored by the server-side evaluation even when the live preview
  honors them. Until fixed, treat extra filters as best-effort and verify
  against a known breach.
- Slack alert messages deep-link to the **monitor page**, not the
  triggering traces ([discussion #15089](https://github.com/orgs/langfuse/discussions/15089))
  — when paged, open the alert, note the window, then go to
  **Tracing → Observations** with the same filter/time range.
- For root-causing after an alert fires, use **Tracing → Observations** in
  Langfuse with the same filter/time range — the observations carry
  latency, token counts, and payload-size metadata per generation.
- After **5 consecutive delivery failures** Langfuse auto-disables the
  automation trigger; re-enable it from the Automations page after fixing
  the endpoint.
