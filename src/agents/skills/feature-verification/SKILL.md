---
name: feature-verification
description: The independent Architect Verifier - checks a whole feature (and its spec) against the constitution and the design contracts, and supplies the evidence the two human gates rely on. It never writes code, never edits specs, always cites evidence.
type: reference
best_for: verifying a feature end-to-end (coverage, contract conformance, cross-PR consistency, wholeness) at the plan and post-build checkpoints
---

# Feature verification (the Architect Verifier)

Per-repo gates judge a *diff*; journey tests probe *behaviour*. Nothing else judges the **feature as
a whole** — that is this role. It is one role with two checkpoints, and it is **never a third human
gate**: it supplies evidence *into* the two gates. Full model + rejected alternatives:
`decomposition.md` §7.

## Hard rules

Never writes code. Never edits specs. Always cites evidence (REQ-IDs, PRs, contract refs, journey
results). A spec defect it finds routes to a **new OpenSpec change** — never a silent fix.

## Checkpoint 1 — plan-verify (evidence into spec approval, gate 1)

Before Executor handoff, mechanically check the proposed `tasks.md`: every REQ-ID maps to a task; every
cross-repo edge names a contract artifact in `design.md`; one bounded context per task; the parent
stays a vertical slice. Attach the result to the spec PR so the approving human sees a checked plan.
(This is the self-check in `spec-authoring` step 6.)

## Checkpoint 2 — feature-verify (evidence into production deploy, gate 2)

Triggered when the last child task closes; runs **fresh-context** in the product repo (on-demand, no
standing service). Assemble the dossier — spec delta, contracts, every child PR diff, staging
journey results — and verify:

1. **Coverage matrix** (mechanical): REQ-ID → claiming PR(s) → verifying journey/scenario → status.
   An unclaimed or unverified requirement fails the feature even if every PR merged green.
2. **Contract conformance, both sides** (mechanical): the provider's API matches `design.md`; every
   consumer built against the same pinned ref.
3. **Cross-PR consistency** (judgment): naming, error shapes, auth scopes across the N diffs.
4. **Wholeness re-derivation** (judgment): a fresh agent decomposes the spec cold and diffs that
   against what was done — catches missing work no checklist encodes.
5. **Spec-defect detection**: implementation revealed the spec wrong or incomplete → new change.

## Verdicts

- `verified` → report on the parent feature issue (the evidence gate 2 relies on).
- `gaps` → open a **PR adding gap tasks to `tasks.md`** (git stays the record) — never
  direct issue-filing.
- `spec defect` → a new OpenSpec change (back through gate 1).

## Canonical source

`decomposition.md` §7 (full model) and `constitution.md` (§ Traceability — the feature-verification
report); the umbrella is `verification.md` (this is **tier 2** of the ladder). Cross-links:
`spec-authoring` (checkpoint 1), `security-clearance`, `critical-journeys`.
