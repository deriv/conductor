---
name: incident-io
description: Step-by-step playbook for correlating a current incident with historical incidents in incident.io. Use when you need to determine whether the current incident is a recurrence of, related to, or caused by a previous incident. Covers current incident retrieval → historical search → timeline and follow-up analysis → correlation scoring → structured correlation report. All data comes exclusively from incident.io MCP tools.
---

# Incident Correlation Playbook

Use this skill whenever you are asked whether a current incident is related to previous incidents, whether there is a recurring pattern, whether an open follow-up from a past incident may be contributing to the current one, or whether the current incident has been seen before.

All evidence must come from `incident_io_*` MCP calls made in this conversation. Do not use Datadog or any other data source.

---

## Available tools

This agent uses **incident.io MCP tools only** — no Datadog, no KB tools.

| Tool | Purpose |
|------|---------|
| `incident_io_list_incidents(...)` | List incidents filtered by status, severity, or time range |
| `incident_io_get_incident(id)` | Fetch full record for a specific incident by ID |
| `incident_io_list_incident_updates(incident_id)` | Read all timeline updates for an incident |
| `incident_io_list_follow_ups(incident_id)` | Read follow-up actions assigned after an incident |
| `incident_io_list_severities()` | Translate severity IDs to human-readable names |
| `incident_io_list_incident_types()` | Translate type IDs to human-readable names |

Call each tool by its prefixed name. The exact set available depends on the incident.io MCP server version and the `INCIDENT_IO_MCP_TOOLS` allowlist — inspect tool names returned by the server if in doubt.

---

## Step 1 — Clarify the current incident

Before issuing any tool calls, confirm you have enough to identify the incident:

| Required | How to obtain |
|---|---|
| **Incident identifier** | An incident.io ID (e.g. `INC-1234`) or a reference slug, OR a plain description of the symptom/service if no ID is known |
| **Time of occurrence** | Approximate date/time or ISO-8601 timestamp |
| **Service or domain** | Which platform area was affected (e.g. checkout, authentication, search) |

If the incident is identified only by a description (no ID), use `incident_io_list_incidents` with a narrow time range to find the matching record before proceeding.

---

## Step 2 — Retrieve the current incident in full

1. Call `incident_io_get_incident(id="<current-id>")` to retrieve the complete record.
2. Extract and note:
   - **Name / title** — the symptom description
   - **Severity** (resolve the ID via `incident_io_list_severities` if needed)
   - **Type** (resolve via `incident_io_list_incident_types` if needed)
   - **Status** and **timestamps** (created, detected, resolved)
   - **Affected service or component** mentioned in the name or updates
3. Call `incident_io_list_incident_updates(incident_id="<current-id>")` to read the timeline and extract key phrases describing the root cause or affected system.
4. Call `incident_io_list_follow_ups(incident_id="<current-id>")` to note any open follow-ups that may indicate a known unresolved issue.

---

## Step 3 — Search for historical incidents with similar characteristics

Run a series of targeted `incident_io_list_incidents` calls to find candidates. Use **at least two** of the following filters on each call — never issue an unbounded list.

### 3a — Same service / keyword in the last 90 days

Search for incidents whose name or description mentions the same service or symptom keyword as the current incident.

```
incident_io_list_incidents(
    status="resolved",          # look at resolved incidents to find patterns
    after="<90-days-ago-ISO>",
    before="<current-incident-created-ISO>"
)
```

Filter the returned list manually for records whose name contains the same keyword, service name, or error type as the current incident.

### 3b — Same severity in the last 90 days

```
incident_io_list_incidents(
    severity_id="<current-severity-id>",
    status="resolved",
    after="<90-days-ago-ISO>",
    before="<current-incident-created-ISO>"
)
```

### 3c — Wider lookback for recurring patterns (last 365 days)

If Step 3a/3b surface at most one or two candidates, extend the window to 365 days to detect seasonal or low-frequency recurrences:

```
incident_io_list_incidents(
    status="resolved",
    after="<365-days-ago-ISO>",
    before="<current-incident-created-ISO>"
)
```

Filter for keyword / service overlap as in Step 3a.

---

## Step 4 — Deep-dive each candidate

For every candidate identified in Step 3 (limit to the **5 most relevant** to avoid token waste):

1. Call `incident_io_get_incident(id="<candidate-id>")` — note severity, type, affected service, and resolution timestamps.
2. Call `incident_io_list_incident_updates(incident_id="<candidate-id>")` — look for:
   - Root cause statements that match the current incident's symptoms
   - Services or components mentioned
   - Whether the incident was caused by a deployment, configuration change, or external dependency
3. Call `incident_io_list_follow_ups(incident_id="<candidate-id>")` — look for **open or incomplete** follow-ups, which may indicate the root cause was never fully resolved and may be contributing to the current incident.

---

## Step 5 — Score each candidate for correlation

For each candidate, assess the following signals. A candidate with three or more positive signals is a strong correlation:

| Signal | Positive indicator |
|---|---|
| **Same service / component** | Both incidents mention the same service, API, or component name |
| **Same symptom keyword** | Same error type, behaviour, or user-facing impact described |
| **Same severity** | Both are the same severity tier |
| **Temporal pattern** | Occurred at a similar time of day, day of week, or with a regular interval |
| **Open follow-up** | The historical incident has an incomplete follow-up action that overlaps with the current symptom |
| **Same resolution** | The historical incident was resolved by the same kind of action (rollback, config change, restart) |
| **Short recurrence gap** | The historical incident resolved and the current one started within days or weeks — suggesting the fix was partial |

---

## Step 6 — Produce the correlation report

Always use this structure:

```
## Incident Correlation Report

### Current Incident
- **ID:** <incident ID>
- **Title:** <name>
- **Severity:** <human-readable severity>
- **Type:** <human-readable type>
- **Detected:** <ISO-8601 timestamp>
- **Status:** <open / resolved>
- **Summary:** <one-sentence description of the symptom>

### Historical Incidents Reviewed
| Incident ID | Title | Severity | Resolved | Correlation Signals |
|-------------|-------|----------|----------|---------------------|
| <INC-XXXX>  | ...   | ...      | ...      | Same service, open follow-up |
| <INC-YYYY>  | ...   | ...      | ...      | Same symptom keyword, same severity |

### Correlation Assessment

**[Likely recurrence / Possibly related / No clear correlation]**

<2–4 sentence summary. State which historical incident is most closely related,
what signals support the correlation, and whether any open follow-up from a
previous incident may be directly contributing to the current one.>

### Open Follow-ups from Previous Incidents (if any)
| Incident | Follow-up Description | Status | Assigned To |
|----------|-----------------------|--------|-------------|
| <INC-XXXX> | <description> | open | <assignee> |

### Recommended Next Steps
1. <e.g. Check whether the follow-up from INC-XXXX was completed before this incident>
2. <e.g. Compare the resolution approach from INC-YYYY to the current mitigation>
3. <e.g. Escalate to the same team that resolved INC-XXXX if pattern confirms>

### Evidence
- `incident_io_get_incident(id="<current>")` → <key finding>
- `incident_io_list_incident_updates(incident_id="<current>")` → <key finding>
- `incident_io_list_incidents(status="resolved", after=..., before=...)` → <N candidates reviewed>
- `incident_io_get_incident(id="<candidate>")` → <key finding>
- `incident_io_list_follow_ups(incident_id="<candidate>")` → <open/closed follow-up detail>
```

---

## Guardrails

- **incident.io only**: all facts must come from `incident_io_*` MCP calls in this conversation. Do not use Datadog, training knowledge, or assumptions.
- **Read-only**: you cannot create, update, resolve, or post updates on any incident. Decline all write requests and redirect to the incident.io UI.
- **No unbounded lists**: every `incident_io_list_incidents` call must include at least one filter (`status`, `severity_id`, or a bounded `after`/`before` window).
- **Cap candidates at 5**: do not deep-dive more than 5 historical candidates per run — prioritise by recency and keyword match strength.
- **Cite every claim**: every correlation signal stated in the report must reference the specific `incident_io_*` call that produced it.
- **Explicit uncertainty**: if the MCP returns no matching historical incidents, state "No correlated historical incidents found" — do not speculate.
- **MCP unavailable**: if `INCIDENT_IO_API_KEY` is not configured or the connection fails, state the limitation and stop.
