---
name: datadog-query-guide
description: >
  Datadog log and event query construction guide.
  Covers the *: wildcard attribute syntax, structured query patterns,
  bounded time windows, fair-use limits, and empty-result handling.
  Read this BEFORE calling search_datadog_logs or search_datadog_events.
  Do NOT use for agent wiring, MCP setup, or credential configuration.
---

# Datadog Query Guide

## When to read this skill

Read this skill **immediately before** constructing the arguments for
`search_datadog_logs` or `search_datadog_events`. Apply the guidance
below to every query you issue in the current turn.

---

## Wildcard attribute query: `*:"<value>"`

The `*:` prefix matches a value **across every indexed attribute** in the
log or event record — without needing to know the exact field name.

Use it whenever you have a concrete identifier (transaction ID, request ID,
order ID, batch ID, reference ID, account number, etc.) but do not know
which Datadog attribute stores it.

**Syntax**

```
service:<service_tag> *:"<identifier>"
```

**Examples**

```
service:batch-worker *:"batch-id-456"
service:orders-api *:"txn-abc-123"
service:orders-api *:"req-789" status:error
```

> Always combine `*:` with a `service:` tag and a tight `from`/`to` time
> window. A bare `*:"<value>"` with no service or time scope is expensive
> and risks hitting rate limits.

---

## Query construction checklist

Follow this order every time:

1. **Service tag first** — `service:<tag>` (see your agent's prompt for the
   correct, required service name; never substitute or omit it).
2. **Identifier next** — use `*:"<value>"` to search any field, or
   `@<attribute_name>:<value>` if you know the exact attribute.
3. **Status / level filter when relevant** — `status:error`, `status:warn`.
4. **Bounded time window always** — use the 4-hour default if no window is
   specified; pass explicit `from` and `to` on every call — never leave either
   parameter open-ended.

---

## Default time window

When the user has not specified a time range, call `get_current_date()` to
obtain the current UTC datetime, then default to:

- `from`: current UTC datetime minus 4 hours
- `to`: current UTC datetime

Stretch the window whenever evidence warrants it:

- If the incident timestamp provided by the user falls before the 4-hour
  window, set `from` to that timestamp (minus a 30-minute lead-up).
- If early queries surface logs that began before the current `from`, extend
  `from` to cover the full onset.
- If the incident spans multiple hours or is still ongoing, widen `to`
  accordingly.

Always document the actual `from`/`to` used in the Evidence section of the
report.

---

## Common patterns

| Goal | Query string |
|------|--------------|
| Error sweep | `service:<tag> status:error` |
| Find by identifier (any field) | `service:<tag> *:"<identifier>"` |
| Find by known attribute | `service:<tag> @field_name:<value>` |
| Errors for a specific identifier | `service:<tag> *:"<identifier>" status:error` |
| Multiple identifiers | `service:<tag> (*:"<id1>" OR *:"<id2>")` |

For events (deployments, monitor alerts, infra changes):

```
search_datadog_events(query="service:<tag>", from=<start>, to=<end>)
```

---

## If one identifier returns nothing

Try the next available identifier before broadening the time window. Walk
the chain: `request_id` → `reference_id` → `external_reference_id` →
`order_id` → account number. Only fall back to a `status:error` sweep after
exhausting specific identifiers.

---

## Fair-use limits

The Datadog MCP is subject to org-wide limits:

- **Burst:** 50 requests per 10 seconds
- **Daily cap:** 5 000 tool calls per day

To stay within limits:

- Prefer **one well-shaped query** over many sequential broad pulls.
- Never iterate over large time ranges page-by-page when a tighter window
  would suffice.
- Scope every query by `service` tag and a specific `from`/`to` range.

---

## Empty result handling

An empty Datadog result is a **finding, not an error**.

- Record it as "no matching logs/events found for `<query>` in `<window>`".
- Do **not** retry the same query expecting a different answer.
- Do **not** broaden the query or time window speculatively without a
  concrete reason.

---

## If the Datadog MCP is unavailable

State the limitation plainly (e.g., "Datadog MCP is unavailable; log
cross-check could not be performed") and stop pursuing that line of
enquiry. Do **not** fall back to other data sources (filesystem, prior
memory, training knowledge) to answer log or event questions.
