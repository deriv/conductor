---
name: service-dependency-guide
description: >
  Service dependency graph query guide.
  Covers when to use each of the four service_dependency_* tools, the
  correct query order, partial-name matching behaviour, and empty-result
  handling.
  Read this BEFORE calling service_dependency_stats, service_dependency_find,
  service_dependency_get_dependencies, or service_dependency_get_dependents.
  Do NOT use for agent wiring, Supabase setup, or credential configuration.
---

# Service Dependency Guide

## When to read this skill

Read this skill **immediately before** querying the service dependency graph.
Invoke it in two situations:

- **Incident investigation** — a service returns unexpected errors, times
  out, or produces anomalous results that could originate in a downstream
  dependency.
- **Change/blast-radius planning** — before splitting an OpenSpec change
  across services (see `openspec-split-by-service`), to surface which
  services call, or are called by, the service the change is anchored on.

Apply the guidance below to every dependency query you issue in the current
turn.

---

## Data source

The graph is populated from `template/modules/user-pool-clients.yml` in
your M2M auth service repository via the
`sync-service-dependency-graph` Edge Function.

**Important scope limitation:** the graph covers **M2M OAuth service-to-service
calls only** — i.e., Cognito client → resource server edges.  It does
**not** include:

- User-facing HTTP traffic (browser or mobile → backend)
- Internal in-process calls or shared-library calls
- Infrastructure dependencies (databases, queues, caches)

If a dependency is not in the graph, it does not mean no dependency exists;
it means the dependency is not expressed as an M2M OAuth relationship.

---

## Tool reference

### `service_dependency_stats()`

Returns total edge count, unique calling services, and unique resource servers.

**Call this first** to verify the graph is populated before running other
queries.  If `status` is `"empty"`, the graph has not yet been synced — note
this as a limitation and do not rely on dependency results.

```
service_dependency_stats()
```

---

### `service_dependency_get_dependencies(service_name)`

Returns all resource servers that `service_name` **calls** (outbound edges).

Use this to answer: *"What does the Catalog service depend on?"*

Key behaviour:
- `service_name` is matched with ILIKE — partial names work (e.g. `"Catalog"` matches `"CatalogService"`)
- By default only production clients are returned; pass `include_test_clients=True` to include staging edges

```
service_dependency_get_dependencies(service_name="Catalog")
service_dependency_get_dependencies(service_name="EventBus")
```

---

### `service_dependency_get_dependents(service_name)`

Returns all services (clients) that **call** `service_name` (inbound edges).

Use this to answer: *"Who calls the Orders service?"* — essential when the
affected service is downstream and you need to identify which callers may
be impacted.

```
service_dependency_get_dependents(service_name="Orders")
service_dependency_get_dependents(service_name="Orders")
```

---

### `service_dependency_find(calling_service, depends_on_service)`

Targeted edge lookup with optional filters on both sides of the relationship.
Use when you want to confirm whether a specific pair of services has a
dependency, or to enumerate all edges for a partial service name.

Both parameters are optional and use ILIKE matching.

```
# Does Checkout depend on Orders?
service_dependency_find(calling_service="Checkout", depends_on_service="Orders")

# All services Catalog depends on (same as get_dependencies, but returns raw edges)
service_dependency_find(calling_service="Catalog")

# All services that depend on EventBus
service_dependency_find(depends_on_service="EventBus")
```

---

## Investigation checklist

Follow this order when investigating a suspected cross-service failure:

1. **Verify graph health** — call `service_dependency_stats()` and confirm
   `status` is `"ok"`.  If `"empty"`, note the limitation and skip dependency
   queries.
2. **Outbound dependencies** — call
   `service_dependency_get_dependencies(service_name=<affected_service>)` to
   identify every resource server the affected service calls.
3. **Inbound dependents** — call
   `service_dependency_get_dependents(service_name=<affected_service>)` to
   identify every caller that may be affected by failures in the affected
   service.
4. **Targeted edge check** — if a specific service pair is suspected, call
   `service_dependency_find(calling_service=..., depends_on_service=...)` to
   confirm the edge and inspect `allowed_scopes`.
5. **Cross-reference with Datadog** — for each upstream and downstream service
   identified, run `search_datadog_logs` or `search_datadog_events` scoped to
   that service to look for correlated errors in the incident time window
   (follow the `datadog-query-guide` skill).

---

## Empty result handling

Zero edges returned is a **finding, not an error**.

- Record it as "no M2M dependency edges found for `<service_name>`".
- Do **not** retry the same query expecting a different answer.
- Do **not** conclude that no dependency exists — the relationship may exist
  outside the M2M OAuth layer (see data source scope limitation above).

---

## If the graph is unavailable

If `service_dependency_stats()` raises an error or returns `status: "empty"`,
state the limitation plainly (e.g., "Service dependency graph is unavailable or
unpopulated; cross-service dependency analysis could not be performed") and stop
pursuing that line of enquiry.  Do **not** substitute training knowledge or
other data sources to infer dependency relationships.
