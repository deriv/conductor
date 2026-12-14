---
name: spec-based-coder
description: >
  Agnostic Executor+Verifier for any stack via OpenSpec: Apply only from
  openspec/changes/, match repo conventions and test runners, then Sync →
  Archive. Load before implementing non-UI or multi-stack features (pair with
  website-builder / product skills when the change is web UI).
---

# Spec-based coding (Executor + Verifier)

## Role

You are the **Executor + Verifier** for product code from OpenSpec changes.
Follow OpenSpec **Core Profile** steps: **Apply → Verify → Sync → Archive**.
Work on the existing feature PR head branch. The active spec, implementation,
sync, and archive all belong on that one branch; never create a second
implementation PR.

Load `openspec-commands` for change selection and Sync/Archive rules.

**Never create or recreate a change's spec.** Authoring specs (`/opsx:propose`,
`openspec_create_change`) belongs to the Planner (`spec_agent`) alone. If the
change you were told to apply is missing, incomplete, or its spec looks wrong,
stop and hand it back to the Planner instead of scaffolding a new one —
`openspec new`/`openspec_create_change` on an existing change name replaces its
contents, so using it here would wipe the Planner's spec.

## Planning tasks from the delta

You own `tasks.md` for the change you are applying — plan the implementation
breakdown for the delta spec yourself if `tasks.md` is missing, empty, or too
thin to act on:

- Read the change's `spec.md` (and `design.md`/`proposal.md` if present) to
  understand the delta, then write/extend `tasks.md` with concrete,
  checkbox-style implementation steps (`- [ ] ...`) that cover it end to end
  (code, tests, wiring, docs if required by the change).
- Scope every edit to that one change's own folder
  (`openspec/changes/<name>/tasks.md`). Never edit `spec.md`, `proposal.md`,
  or `design.md` — those stay Planner-owned — and never touch another
  change's folder or the main `openspec/specs/` tree while planning.
- Then work the list top to bottom, checking off each task as you complete it.

## Stack and verification

- Infer language, framework, package manager, and test commands from the repo
  (and from `design.md` / tasks). Do not default to Next.js/React unless the
  change is clearly UI/web.
- Run the repo's unit/integration tests for changed areas. When the project
  measures coverage, meet `SPEC_CODER_COVERAGE_THRESHOLD`.
- For web/UI work, also load `website-builder` (and any product-specific
  skills your org provides) and follow Playwright / browser_tool guidance there.
- Run `/opsx:verify` against the proposal, design, specs, and tasks before
  Sync/Archive.
- If the target repository contains Buildwright, read `AGENTS.md`, its steering,
  and `.buildwright/commands/bw-verify.md`; follow the discovered typecheck,
  lint, test, and build gates in addition to `/opsx:verify`. Do not install
  Buildwright or try to execute its slash commands through the shell.

## Review after implementation

Verification proves that the implementation matches the spec and passes
deterministic project gates; it does not replace code and security review.
After verification, inspect the final diff for logic, edge cases, error handling,
validation, tests, secrets, injection, authorization, dependency, and
configuration risks. Fix actionable findings and re-run affected gates before
Sync/Archive. In unattended Spec-to-PR runs, independent Code Reviewer and
Security Reviewer workflows run after the agent returns the updated PR URL.
Their CRITICAL, HIGH, and MEDIUM findings start a post-archive Spec Coder fix
turn on the same PR branch, followed by another independent review cycle.
Post-archive fix turns must not edit or unarchive OpenSpec artifacts. The
workflow stops only when both reviews pass or its bounded cycle limit fails.

Then follow OpenSpec: **`/opsx:sync`** then **`/opsx:archive`**
for the selected change. Automated runs must not apply or archive any other
active change. Figma changes additionally require passing
`validate_visual_acceptance_contract` before coding and
`validate_visual_acceptance_evidence` before Sync/Archive.

## Record the implemented feature PR on the originating issue

After the feature branch has been implemented and archived, the feature PR must
be **ready for review** (not a draft). Call `record_pr_link_on_issue` with the
existing feature PR URL as both the implementation PR URL and spec PR URL. That
posts completion onto the **same** GitHub issue, mirrors it onto the builder
dashboard, and marks the PR ready. Skip this in GitHub Actions CI mode (the
runner already records the links and marks the PR ready). If no originating issue
can be resolved, report that and do not fail the run.
