---
name: ui-standards-audit
description: Always-on companion UI/visual/design standards lens. REQUIRED whenever the user asks for a UI/UX audit, UIUX review, visual audit, design audit, visual QA, UI standards review, explore/discovery, journey audit, or app testing with visual/design focus — chat or cron. Load before the first audited screen. Pair with mobile-usability-audit on native hunts only; web-only hunts skip that skill. During journeys apply lightly on every new screen/state; for full UI standards or design-quality audits route to focused ui-* sub-skills.
---

# UI Standards Audit

## On this agent (discovery)

- Web: `browser_tool` + `web-discovery`. Native: `mobile_tool` + `mobile-discovery`.
  Never Maestro or quality-automation device-driver skills.
- Web-only hunts: load this skill; skip `mobile-usability-audit`. Native hunts:
  load both.
- Artifact root is the `bug-search` session workspace
  (`<session_workspace>/bug-search/<run-slug>/`), not `$RUN_DIR`. Write
  findings to `audit/raw_findings.md` and evidence under `audit/evidence/`
  there. Follow `bug-search` for the tree and finding template.

Pick the sub-skills that match the request; for a full audit run all of them, ending with ui-consistency-sweep.

- ui-visual-hierarchy — primary actions, emphasis, labels vs data
- ui-layout-spacing — white space, grouping, alignment, max widths
- ui-typography — line length, alignment, type scale, casing
- ui-color-contrast — contrast ratios, semantic colors, dark mode
- ui-depth-separation — borders, shadows, elevation
- ui-components-states — buttons, forms, empty/loading/edge states
- ui-imagery-icons — image treatment, icon consistency
- ui-consistency-sweep — cross-screen comparison (run last)

## Journey Mode

Use this as an always-on visual companion for chat-driven UI/UX / visual / explore / discovery / journey / test sessions and user journey cron runs — not as a separate end-of-journey phase. On native hunts also load `mobile-usability-audit`. On web-only hunts do not.

**Skill gate (mandatory):** When the user asks for a UI/UX audit, UIUX review, visual audit, design audit, explore, discovery, journey audit, or app testing with visual/design focus, load/read this skill (`ui-standards-audit`) before the first audited screen. On native hunts also load `mobile-usability-audit`. Route to focused `ui-*` sub-skills as needed. Say which skills you loaded. Do not wing a visual review from general knowledge alone.

Load/read this skill before the first audited app screen. Apply it on each screen/state while the journey is running; do not wait until the final report to read audit instructions or review collected screenshots.

For every newly reached screen, dialog, bottom sheet, permission prompt, loading state, error state, confirmation state, expanded/collapsed state, form state, CTA state, and navigation state:

1. Capture or receive the exact current screenshot and any available snapshot or manual traversal evidence.
2. In cron journey mode, the main journey agent reviews this evidence immediately, before the next tap, type, swipe, navigation, or recovery action.
3. Use `ui-standards-audit` and the relevant focused `ui-*` sub-skills for this single screen/state. On native hunts also apply `mobile-usability-audit`.
4. Append compact structured candidates directly to `audit/raw_findings.md`. Each candidate must include title, type, severity, confidence, evidence source, visual confirmation, evidence file, observed, expected, user impact, guideline, and recommendation.
5. Verify any suspected violation before writing it:
   - visual hierarchy, spacing, typography, color, depth, imagery, icon, and component-state claims require screenshot review of the exact state;
   - component enablement, selected state, focus, or semantic mismatch claims may also require snapshot, manual traversal, or before/after evidence.
6. If a verified violation is present, append it immediately to `audit/raw_findings.md` using the normal mobile raw finding format before continuing the journey.
7. Save or copy finding-specific evidence under `audit/evidence/`.
8. Cite the focused sub-skill, such as `ui-layout-spacing` or `ui-components-states`, in `Principle/guideline` or `Notes for triage`.
9. Continue the journey unless the UI problem is a true blocker.

Do not wait for the final summary to record UI standards findings. Do not batch screenshots for end-of-journey review. Do not create a separate UI standards report during journey runs. Do not write unverified UI suspicions to `raw_findings.md`; collect the missing evidence immediately while the state is current or leave the suspicion out.

## Output Format
Use the standard artifact format for all UI standards findings:
- Append supported violations to `audit/raw_findings.md` using the normal mobile raw finding format.
- Reference exact screenshot / dump evidence from `audit/evidence/`.
- Do not produce a separate table report. During journey runs, convert UI standards violations into the normal mobile raw finding format and cite the relevant `ui-*` standard in `Principle/guideline` or `Notes for triage`.

Shared rules for every sub-skill:
1. Screenshot each screen state before evaluating (default, populated, empty, error, loading where reachable).
2. Report only genuine violations; never pad.
3. Severity: high = misleading/unusable; medium = clearly off-standard and user-visible; low = polish.
4. For a full audit, note systemic themes (3+ violations sharing a root cause) as findings or notes inside `raw_findings.md`.
