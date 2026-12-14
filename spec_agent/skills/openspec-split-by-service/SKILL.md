---
name: openspec-split-by-service
description: >-
  Guide for splitting an OpenSpec change that spans multiple services into
  one capability spec per service, with that service's repository planned
  and confirmed before its spec is written. Use during Propose Flow when a
  change is not scoped to a single, obvious service.
---

# Split an OpenSpec Change by Service

Use this skill during Propose Flow (`openspec-propose`) whenever a requested
change plausibly touches more than one service. It extends, and does not
replace, `openspec-propose` — the artifact-creation loop and dependency
ordering rules from that skill still apply.

## When to split

Split into multiple capability specs when:

- The user's request names more than one service or repository explicitly, or
- The proposal or design work surfaces a cross-service interaction (for
  example, a new endpoint that both a gateway service and a downstream
  service must implement).

Do not split when the change is naturally scoped to a single service — one
`specs/<capability>/spec.md` is enough in that case, matching the default
`openspec-propose` behavior.

## Splitting checklist

1. **Identify the anchor service** — the service most directly named or
   implied by the user's request.
2. **Query the service dependency graph for the anchor service.** Follow the
   `service-dependency-guide` skill's tool reference and query order:
   - Call `service_dependency_stats` first. If `status` is `"empty"` or the
     call fails, note the limitation and move to step 3 using only the
     services named in the request or found in the codebase — do not retry.
   - Otherwise call `service_dependency_get_dependencies(service_name=<anchor>)`
     and `service_dependency_get_dependents(service_name=<anchor>)` to collect
     every service the anchor calls and every service that calls the anchor.
     Add each hit to the candidate service list alongside anything the user
     already named explicitly.
   - The graph only covers machine-to-machine OAuth call edges, so it can
     under-report but not over-report: a hit is a strong candidate, but an
     empty or unavailable result means "no signal from this graph," never
     "no other service is involved" — still apply your own judgment and
     codebase knowledge on top.
3. **Propose a service list to the user** before writing artifacts, labeling
   where each candidate came from so the user can tell a confirmed mention
   from a graph-derived guess:
   - "This change touches: `<service A>` (named in your request), `<service
     B>` (calls `<service A>` per the dependency graph). Does that match
     your understanding, or is there a service missing or one that
     shouldn't be included?"
   - Never finalize the service list without this confirmation — a
     dependency-graph hit is a candidate to confirm, not an automatic
     inclusion.
4. **Plan and confirm each service's repository now, in the same
   conversation turn as the service-list confirmation** — do not wait until
   delivery. Follow the repository-question procedure in
   `openspec-deliver-multi-repo` (Step 2): look up the confirmed-mappings
   tally, fall back to `service-repo-registry`'s naming patterns and a
   GitHub search, present suggestions, and wait for the user's answer. For
   any service with no existing repository, follow that skill's
   new-repository recommendation (Step 4) and mark the service pending
   rather than blocking.
5. **Create one capability spec per confirmed-or-pending service**, named
   `specs/<service-kebab-name>/spec.md`, following the normal
   `openspec-propose` artifact loop and dependency order. A service's spec
   is written once its repository question has been answered (confirmed
   existing repository or acknowledged pending-new), never before.
6. **Capture cross-service decisions in `design.md`**, including:
   - The order services must be delivered or implemented in, if any
   - Interface or contract expectations between services (request/response
     shapes, event names, shared schemas)
   - Any service whose spec depends on another service's spec being merged
     or implemented first

## Guardrails

- Plan and confirm each service's repository (Step 4) **before** writing
  that service's capability spec (Step 5) — never the other way around.
  Delivery Flow (`openspec-deliver-multi-repo` skill) reuses this plan
  instead of asking again.
- Always run the Step 2 dependency-graph query before presenting the
  candidate service list — do not skip straight to asking the user without
  checking it first. An empty or unavailable graph is not a blocker: note
  the limitation and continue with step 3 using the services you already
  know about.
- Keep every capability spec independently readable — a reviewer looking at
  only one service's spec should still understand what that service must do.
- **Never write one combined spec that covers multiple services.** A shared
  spec bundle used by every service is exactly what this skill exists to
  prevent — even when services are tightly coupled or the requirements
  overlap, each confirmed service gets its own
  `specs/<service-kebab-name>/spec.md`. Delivery sends each repository only
  its own capability spec, never a bundle of everyone's specs, so a shared
  spec here would leak unrelated services' requirements into every
  repository.
- If you notice an existing change already has one shared spec covering
  more than one service, split it into per-service specs — planning each
  service's repository per Step 4 if that hasn't happened yet — before
  continuing to Delivery Flow.
