---
name: spec-authoring
description: Draft an OpenSpec change (proposal, spec, design, tasks) from an approved PRD + mockup, following the org engineering constitution and each repo's openspec/config.yaml rules. Step 4 of the authoring pipeline.
inputs: a PRD (brief.md) + mockup.html in openspec/changes/<change>/
outputs: "proposal.md, specs/<capability>/spec.md, design.md, tasks.md (with surface:/depends: tags)"
type: workflow
best_for: turning approved product intent into a reviewable OpenSpec change PR
---

# Spec authoring (OpenSpec, org house rules)

## When to use

Step 4 of the authoring pipeline, after `prd-development` + `product-mockup`. Drafts the change; a
human approves it at the spec gate (gate 1 — merge to `main`). Use OpenSpec authoring only
(`/opsx`); the build runs on the org's gated golden-path loop, never OpenSpec's implement step
(constitution § Workflow boundary). Pin the OpenSpec version to the one recorded in
`constitution.md` (§ Operational policy) — never float it per-repo.

## Canonical rules (this skill *applies* them — it doesn't restate doctrine)

Authoritative rules live in the org **engineering constitution** (in `org-skills`) and each
product repo's `openspec/config.yaml` (`rules:` block). In brief:

- Specs describe **WHAT and WHY only** — never HOW (no stack, frameworks, file paths).
- **The change rule** decides whether a request needs a spec delta at all: *"if a better AI rebuilt
  this from the specs alone, would this change be lost?"* Yes → spec first. No → code-only fix.
  Corollary: omitted WHAT is a defect, equal to transcribed HOW.
- Each requirement is one testable **SHALL** (EARS style) with a `####` GIVEN / WHEN / THEN
  scenario **and a stable ID** (`<!-- req:REQ-<capability>-<slug> -->`, assigned once; rewording
  keeps the ID). PRs cite these IDs; journey tests reference the IDs they verify.
- One capability per spec (kebab-case); include measurable success criteria and an "Out of scope".
- For any **API-surface change**, state the auth scope and exactly who may call the endpoint —
  and `design.md` carries the **binding API contract** (endpoints, schemas, auth scope, error
  shapes) so api / web / mobile tasks build against it in parallel.
- Visual/styling intent is **WHAT**, not HOW: a named reference site/brand to match, or an
  explicit look-and-feel requirement, is a normal testable requirement — capture it as a SHALL +
  GIVEN/WHEN/THEN scenario in `spec.md` (e.g. "the page SHALL visually match `<reference>`'s
  palette/typography") instead of leaving it implicit. The concrete mechanism to hit that
  requirement (design system, Tailwind, custom CSS) is HOW and belongs in `design.md`'s styling-approach
  choice, not the spec.
- `tasks.md`: one task = one per-repo unit; tag each `<!-- id: surface: depends: -->`; include a
  journey/E2E task. With a binding contract, web/mobile may depend only on db.

## Steps

1. **Read the inputs.** The approved `brief.md` (intent) and `mockup.html` (flow + demo states).
   Name the capability (kebab-case) — one capability per spec.
2. **proposal.md.** Lead with a **one-paragraph summary** — reviewers and the Executor read the
   first prose paragraph as the feature summary, so make it crisp — then Why and
   What-changes.
3. **specs/&lt;capability&gt;/spec.md.** One SHALL per requirement + a GIVEN/WHEN/THEN scenario +
   a REQ-ID. Measurable success criteria and an **Out of scope**. Every demo state in the mockup
   maps to a requirement (that mapping is what keeps mockup and spec honest). If the PRD/user
   names a reference site or brand to match, run `reference-design-capture` now and cite the
   resulting `design-tokens.json` from that requirement's scenario, so the styling requirement
   traces to evidence like any other requirement.
4. **design.md.** The **binding API contract** for any API-surface change (endpoints, schemas,
   auth scope + who may call, error shapes) plus tech choices — including a **styling approach**
   choice for any UI work (design system components, Tailwind utility classes, custom CSS modules/files,
   or a mix, and why). This is the HOW — it never leaks into the spec; with a binding contract
   web/mobile build in parallel against it.
5. **tasks.md + acceptance journeys.** One task = one per-repo unit; tag each
   `<!-- id: surface: depends: -->`; include a journey/E2E task. From the spec's GIVEN/WHEN/THEN
   scenarios + the mockup's demo states, write the **acceptance journey cases now** — human-readable
   and REQ-ID-tagged (the journey task turns them into executable Playwright/Maestro *at implementation
   only*; api-only REQs get acceptance/contract scenarios, not a browser journey). With a binding
   contract, web/mobile depend only on db. Surface→repo mapping
   is per-product in `openspec/config.yaml`.
6. **Plan-verify (self-check — decomposition.md §7, checkpoint 1).** Every REQ-ID maps to a task;
   every cross-repo edge names a contract artifact in `design.md`; one bounded context per task;
   the parent stays a vertical slice. Fix gaps before opening the PR.
7. **Open the change PR.** A human approves at the spec gate. `tasks.md` on the feature branch is
   the Executor's work list — do not open a GitHub issue per task.

## Reference

The `your-org-pay-send` change in this repo —
`spec-tasks-to-issues/examples/openspec/changes/your-org-pay-send/` (proposal, spec, design, tasks).
Match its shape and the tag conventions in its `tasks.md`.

## Definition of done

proposal + spec + design + tasks in the change folder; every requirement is a SHALL with a scenario
and a REQ-ID; API-surface changes carry a binding contract in `design.md`; UI work carries a
styling-approach choice in `design.md`; tasks are tagged `id:/surface:/depends:` and include a
journey task; plan-verify passes; the change opens as a PR for the spec gate.
