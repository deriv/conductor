---
name: openspec-deliver-multi-repo
description: >-
  Operational playbook for mapping a change's services to GitHub
  repositories and delivering the full change bundle to each one through a
  same-repo pull request (direct clone, branch, push — no fork), recommending
  a new repository when none exists yet. The repository question (Steps 1-2)
  normally runs during Propose Flow, before capability specs are written
  (agent prompt section 4, and the `openspec-split-by-service` skill); the
  delivery steps (3-6) run once Propose Flow completes. Use this skill
  whenever the user asks to plan or deliver an OpenSpec change to one or
  more repositories.
---

# Plan and Deliver an OpenSpec Change Across Repositories

This is the detailed playbook for repository planning (Propose Flow step 4)
and Delivery Flow (agent prompt section 5). Steps 1-2 (the repository
question) normally run during Propose Flow, before any capability spec is
written — see `openspec-split-by-service` for how this fits into splitting a
change across services. Steps 3-6 (branch, deliver, summarize) run during
Delivery Flow, once all `applyRequires` artifacts for a change are complete,
reusing the plan Steps 1-2 already produced rather than asking again.

## Step 1 — Build the service inventory

List every service this change touches — from the confirmed service list
(single service, or the confirmed list from `openspec-split-by-service`).
This is the table you will map to repositories in Step 2. If this step is
being run late, during Delivery Flow, because Propose Flow somehow skipped
it, build the inventory from the generated capability specs instead (one row
per `specs/<capability>/spec.md`).

## Step 2 — Ask the repository question (single, consolidated)

Ask the user, in **one** question, which repository each service's
capability spec belongs to. Before asking:

- Call `service_repo_registry_lookup` for each capability/service name first.
  A `confidence: "confirmed"` match is a strong suggestion — still surface it
  in the question rather than treating it as a silent default, since the
  user's answer is always authoritative.
- If the lookup has no hit, fall back to the `service-repo-registry` skill's
  static naming patterns and optionally search GitHub for candidate
  repositories matching each service name.

Present suggestions alongside the question, for example:

> Which repository does each of these belong to?
> - `order-timeout-handling` → suggested: `your-org/orders-service` (previously confirmed)
> - `order-notification` → suggested: `your-org/notifications-service`
> - `new-inventory-service` → no existing repository found
>
> Reply with corrections, confirmations, or "create new" for any that need a
> brand-new repository.

Never guess, invent, or silently default a repository. Wait for the user's
answer before touching any repository. Multiple specs may map to the same
repository — that's expected, not an error.

Once the user confirms (or corrects) a repository for a service, call
`service_repo_registry_upsert(service_name, repository, confidence="confirmed")`
for that service before moving on. This is what makes the registry
agent-updatable: the next change for the same service will get a confirmed
suggestion instead of asking cold. Never upsert with `confidence="confirmed"`
for a repository the user has not actually confirmed — an unconfirmed guess
stays a `"suggested"` entry, or isn't written at all.

## Step 3 — Deduplicate and branch

Once the user answers, deduplicate into the unique set of confirmed,
existing repositories. Each one receives exactly one pull request in Step 5,
even if multiple specs map to it.

## Step 4 — Recommend a new repository when none exists

For any capability the user says has no repository yet:

- **Do not** create the repository, push code, or invent a name silently.
  There is no tool in this system that creates GitHub repositories — that is
  an intentional, human-gated step.
- Derive a suggested repository name in kebab-case. For a new Go
  microservice, follow the `service-<name>` convention.
- Suggest the GitHub org (the one configured for this agent).
- For a new Go microservice specifically, point the user at the standard
  service template and the same scaffold steps used elsewhere in this
  system:
  1. Clone the template repository (keep it locally, reuse it for every new
     service).
  2. Run its setup script to scaffold the new service directory, module
     path, and module name.
  3. Create the empty GitHub repository for the new service.
  4. Push the scaffolded code as the initial commit.
- For a non-Go capability, a generic "create an empty private repository
  under the org, named `<suggested-name>`" recommendation is enough.
- Mark that capability **pending** — do not include it in Step 5's delivery
  loop this run. Once the user confirms the repository exists (by name or
  link), treat it like any other confirmed repository on a future turn.

## Step 5 — Deliver to each confirmed repository

For each confirmed, existing repository:

1. **Clone the repository directly.** `origin` IS the upstream repository —
   there is no fork step.
2. **Create a branch** scoped to this change (for example,
   `openspec/<change-name>`).
3. **Recreate the change bundle** inside the clone under
   `openspec/changes/<name>/`. Always include the shared context files —
   `proposal.md`, `design.md`, and `tasks.md` — but only the
   `specs/<capability>/spec.md` files whose capability was mapped to *this*
   repository. Never copy another repository's capability spec into this
   clone, and never write one combined spec describing multiple services —
   each service keeps its own spec file, delivered only to the repository
   it was mapped to (see `openspec-split-by-service`).
4. **Commit and push** the branch directly to `origin` over HTTPS.
5. **Open the pull request against the repository**, with the head set to
   the plain `<branch-name>` (same-repo PR, no fork-owner prefix) and the
   base set to the repository's default branch. The title should name the
   change; the body should list the capability specs included in this
   repository's copy (not every spec from the change) and link to the
   change's other sibling pull requests once known.

## Step 6 — Summarize

Present a summary table with one row per capability/repository, showing
only the spec(s) actually delivered to that repository:

| Repository | Pull Request | Specs Delivered |
|------------|--------------|------------------|
| `your-org/orders-service` | <PR link> | order-timeout-handling |
| `your-org/notifications-service` | <PR link> | order-notification |
| `new-inventory-service` | pending — new repository recommended | new-inventory-service |

If the user has not yet answered the repository question at all, do not
fabricate an answer and do not write to any repository — wait.

## Guardrails

- Never write to, clone, or open a pull request against a repository the
  user has not explicitly confirmed exists.
- Never fabricate an answer to the repository question — wait.
- Never bundle every service's spec into every repository. Each
  repository's copy gets only the `specs/<capability>/spec.md` files that
  were mapped to it — not a shared bundle reused across every service.
- Never write a single combined spec that covers multiple services when
  delivering. If Propose Flow produced one shared spec for a change that
  actually spans multiple services, split it by service (see
  `openspec-split-by-service`) before delivering.
- A recommended-but-not-yet-created repository is not a delivery failure —
  report it plainly as pending and move on to the repositories that are
  ready.
- Never call `service_repo_registry_upsert` with `confidence="confirmed"`
  for a mapping the user has not explicitly confirmed in this conversation.
  The registry is a tally of real answers, not a cache of guesses.
