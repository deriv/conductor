---
name: service-repo-registry
description: >-
  Agent-updatable tally of confirmed service-to-GitHub-repository mappings
  for the spec_agent's repository-planning question, plus static
  naming-pattern hints for services with no tally entry yet. Use when asking
  the user which repository each service's spec belongs to — normally during
  Propose Flow, before the spec is written — to suggest likely candidates
  instead of asking cold. Suggestions only — the user's answer is always
  authoritative.
---

# Service Repository Registry

Read this **before** asking the repository-planning question (Propose Flow
step 4, or Delivery Flow as a fallback if planning was somehow skipped) so
you can present informed suggestions instead of an empty prompt.

## How to use this registry

This is a two-phase lookup: a live, agent-updatable tally backed by the
`service_repo_registry` Supabase table (persists across conversations and
restarts), with the static naming patterns below as a cold-start fallback
for services that have no tally entry yet.

1. For each capability/service in the change, call
   `service_repo_registry_lookup(service_name)` first.
   - A `confidence: "confirmed"` match means this exact mapping was
     confirmed by a user in a previous conversation (or is known ground
     truth from this repo's own sync configuration) — present it as a
     strong suggestion.
   - A `confidence: "suggested"` match or no match at all means there is no
     tally entry yet — fall back to the naming patterns and GitHub search
     below.
2. If the tally has no hit, check the naming patterns and known mappings
   below for a likely repository, and cross-check with a GitHub repository
   search using the service name if you are still unsure.
3. Include your best-guess suggestion **in the same single repository
   question** you ask the user (for example: "orders → likely
   `your-org/orders-service`, correct?"). Never treat a suggestion as
   confirmed without the user's answer.
4. If neither the registry nor a search turns up a plausible repository,
   say so plainly and move to the new-repository recommendation described in
   the `openspec-deliver-multi-repo` skill.
5. **After** the user confirms (or corrects) a repository, call
   `service_repo_registry_upsert(service_name, repository,
   confidence="confirmed")` so the tally is updated for next time. This is
   the only way the registry becomes more accurate over time — do it every
   time, not just when the mapping was previously unknown.

## Known naming patterns

| Service domain | Typical repository pattern | Example |
|-----------------|----------------------------|---------|
| Backend services | `your-org/<service>-service` | `your-org/example-service` |
| Business rules | `your-org/<domain>-business-rules` | `your-org/example-business-rules` |
| Database schemas | `your-org/database-<domain>` | `your-org/database-example` |
| New microservices | `your-org/service-<name>` (scaffolded from `your-org/service-template`) | `your-org/service-example` |

These patterns are illustrative examples — replace them with your
organisation's own naming conventions. They are hints, not guarantees. Repository ownership and naming can differ from
these patterns.

## Guardrails

- **Suggestions only.** Never write to, clone, or open a pull request against
  a repository the user has not explicitly confirmed.
- **Do not silently default.** If unsure, ask rather than guess.
- **One consolidated question.** Fold registry suggestions into the same
  repository-planning question (Propose Flow step 4) — don't ask a separate
  question per service.
- **Only persist real confirmations.** Only call `service_repo_registry_upsert`
  with `confidence="confirmed"` after the user has actually answered the
  repository question for that service — never for a naming-pattern guess or
  a search result the user hasn't confirmed.
