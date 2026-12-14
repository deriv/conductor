---
name: mobile-usability-audit
description: Always-on mobile usability/accessibility/UIUX audit lens. REQUIRED whenever the user asks for a UI/UX audit, UIUX review, usability audit, accessibility review, visual audit, design audit, explore/explore the app, discovery, journey audit, or app testing with quality/UX focus — chat or cron. Also use inline during every journey, screen exploration, and discovery session. Load and read this skill before the first audited screen; pair with ui-standards-audit. Capture candidate findings and evidence while continuing the flow; produce prioritized reports when a dedicated audit is requested.
---

# Mobile Usability Audit

## On this agent (discovery)

- Drive with `mobile_tool` + `mobile-discovery`. Never Maestro,
  emulator-device-driver, or cloud-device-driver.
- OTP via `email-otp` + `get_inbox_tool`, not `mailisk-otp` curl.
- `$RUN_DIR` in this skill means the `bug-search` session workspace
  (`<session_workspace>/bug-search/<run-slug>/`). Follow `bug-search` for
  the tree and finding template (`screenshots/`, `audit/raw_findings.md`,
  `audit/evidence/`).

## Objective

Use this skill as an always-on mobile QA lens while executing journeys, using an app, testing screens, or doing discovery. For every screen and task handled, stay alert to usability, accessibility, trust, conversion, comprehension, and mobile interaction issues, then capture observable candidate findings and evidence as the journey continues.

Be critical but fair. Do not assume the design is correct. Focus on issues that affect task completion, trust, accessibility, discoverability, comprehension, conversion, and user confidence.

## Always-On Audit Lens

Apply this lens whenever you are auditing, exploring, discovering, journeying through, or testing an app with a UI/UX, visual, usability, accessibility, or design focus — in chat sessions and in cron journeys. Do not wait for a separate audit phase. 

**Skill gate (mandatory):** Before the first audited screen of any request that matches UI/UX, UIUX, usability, accessibility, visual, design, explore, discovery, journey audit, or QA/test-with-UX intent, load/read and keep active:
1. `mobile-usability-audit` (this skill)
2. `ui-standards-audit` (and relevant `ui-*` sub-skills)

Say which skills you loaded. Then proceed.

Load/read this skill before the first audited app screen and keep it active for the whole journey. Do not collect screenshots first, do not wait until the final report to read audit instructions, and do not audit screenshots only at the end.

For every screen, task, form, CTA, navigation state, error state, confirmation state, dialog, bottom sheet, and permission prompt:

- Watch for friction in task completion, comprehension, trust, conversion, accessibility, mobile interaction, and recovery.
- During cron journeys, the main journey agent applies this lens inline before leaving each newly reached screen/state.
- Capture suspicious candidates incrementally in `audit/raw_findings.md`.
- Save finding-specific evidence under `audit/evidence/` and reference the evidence filename from the related raw finding.
- Keep the requested journey moving. Do not turn every step into a separate full audit unless the task explicitly asks for a dedicated audit.

## Mobile Input and Keyboard Rules

Evaluate forms and keyboard behavior as a mobile user would experience them. Do not use desktop shortcuts such as `Ctrl+A`, `Ctrl+C`, `Ctrl+V`, `Cmd+A`, or desktop-style Tab navigation during normal mobile audits.

Use mobile conventions:
- Tap the target field.
- Verify the correct field is focused before typing.
- Type/fill in text the way a mobile user would.
- Scroll or swipe when content is hidden.
- Do not dismiss the keyboard unless it is visibly blocking the task.

External keyboard behavior is only in scope when the user or task explicitly requests it. If a null keyboard is configured and the soft keyboard does not appear, do not report that as a bug by itself.

## Screen Observation Bundle
For every newly reached screen or meaningful UI state, capture both semantic and visual context before continuing.

This applies to new pages, dialogs, bottom sheets, pickers, permission prompts, error states, loading states, confirmation states, keyboard-visible form states, and major expanded/collapsed states.

Treat this as a live journey audit stream during cron journey execution. The main journey agent performs the audit inline while it executes the flow.

Capture both a screenshot and a close read of the screen:
- **A quick look at the screen** is enough for routine navigation.
- **For any accessibility or UI-tree claim** (labels, roles, state, order, missing semantics, assistive-tech exposure): you **MUST** do a **full, detailed read of the screen** — every visible label, control, and state, not just what's needed to navigate. A quick navigation-focused look is not enough to accept or reject these claims.
- **Screenshot** → save to `"$RUN_DIR/screenshots/<step>_<state>_<unix-timestamp>.png"` for visual context.

Before the next tap, type, swipe, navigation, or recovery action, inspect the screenshot, apply `mobile-usability-audit`, `ui-standards-audit`, and relevant focused `ui-*` sub-skills, then append verified candidate finding blocks directly to `raw_findings.md`.

Each candidate should include:
- title;
- type;
- severity;
- confidence;
- evidence source;
- visual confirmation;
- evidence file;
- observed;
- expected;
- user impact;
- guideline;
- recommendation.

For screens without candidates, continue the journey. If traceability is useful, append a compact screen note such as `inline audit: no reportable findings`.

Before appending anything to `raw_findings.md`, verify the claim:
- Visual/UI claims must be confirmed by reading the screenshot that shows the exact state.
- **Accessibility or UI-tree / semantic claims MUST be checked with a full, detailed read of the screen** (not just a quick navigation-focused look). Save that detailed read as a `.txt` under `audit/evidence/` (go even deeper if the first read is still sparse). TalkBack notes `.txt` may supplement, not replace, the detailed-read check unless the claim is purely about spoken readout. Looking at the screen only briefly for navigation, or reviewing it only in chat without saving the notes, does not count.
- Interaction or state-change claims must be confirmed with before/after screenshots, detailed screen reads, or both.
- Layout/bounds claims must be visually confirmed first.
- If the right verification is missing, capture it now. If it cannot be verified quickly, do not write it as a finding.

For visual/UI/UX standards checks, use `ui-standards-audit` and its focused `ui-*` sub-skills as the dedicated company UI standards lens during screenshot review. Do not create a separate UI standards report during journey runs; convert supported issues into the normal mobile raw finding format and cite the relevant UI standard in `Principle/guideline` or `Notes for triage`.

After the final audited state, continue to report/compiler steps.

Routine per-screen screenshots are journey context. Keep them in `$RUN_DIR/screenshots/`; do not automatically use them as finding evidence. If the routine screenshot reveals a suspected issue, capture or copy the exact supporting state into `$RUN_DIR/audit/evidence/` before continuing and reference that file from the related finding.

## Mobile Accessibility Checklist

Check accessibility broadly while moving through each journey. For accessibility or UI-tree claims, you **MUST** do a **full, detailed read of the screen** (not just a quick navigation-focused look) and save it under `audit/evidence/` before writing the finding. Screenshots and TalkBack notes may add support; a quick look alone is not enough.

Watch for:

- Missing, vague, duplicated, or misleading accessible labels.
- Incorrect or missing role, state, value, selected, checked, enabled, disabled, expanded, collapsed, loading, or error semantics.
- Visible text, selected values, field values, status, or state that is not exposed in the detailed screen read or TalkBack/manual traversal.
- Screen reader/TalkBack readout that is confusing, incomplete, out of order, or not actionable.
- Interactive elements that are unreachable, hard to focus, incorrectly ordered, or skipped.
- Forms where labels, hints, errors, required state, selected values, helper text, or validation messages are not clearly exposed.
- Dialogs, sheets, pickers, menus, and permission prompts with unclear focus, labels, dismissal, selected state, or recovery path.
- Dynamic changes such as loading, success, error, OTP sent, total updated, disabled/enabled CTA, or progress state not announced or represented.
- Gesture-only actions with no accessible alternative.
- Icon-only controls without meaningful names.
- Navigation, tab, or stepper state that does not expose current location, selected tab, progress, or destination.

## Audit Artifact Workflow
Do not rely on memory to hold the whole audit until the final response. Create audit artifacts at the start of the run and update them incrementally as the app is explored.


Relative layout under `$RUN_DIR` (this skill owns the `audit/` subtree):

```
$RUN_DIR/
├── screenshots/                 # journey step screenshots (sibling; journey skills write here)
└── audit/                       # this skill
    ├── raw_findings.md
    └── evidence/
```

Ensure `RUN_DIR` (calling prompt, or **TOOLS.md** when ad-hoc), then `mkdir -p "$RUN_DIR/screenshots" "$RUN_DIR/audit/evidence"`.

Folder responsibilities:

- `$RUN_DIR/screenshots/` — journey screenshots, debug screenshots, confirmation screenshots, and bug screenshots.
- `$RUN_DIR/audit/raw_findings.md` — raw audit candidate findings and screen notes.
- `$RUN_DIR/audit/evidence/` — audit evidence files referenced by specific raw findings.

Create / update:

- `audit/raw_findings.md` — append every candidate finding, screen note, screenshot reference, and score as soon as it is observed.
- `audit/evidence/` — store audit evidence files for findings and important states.
- Create `raw_findings.md` if missing, with a short header that includes scope/journey, country, and device/platform when known (values from the calling prompt).
- Append candidate findings, screen notes, screenshot references, and scores to `raw_findings.md` during exploration.
- Do not deduplicate, merge, group, rank down, or suppress suspicious candidates.



### Evidence Quality

Evidence attached to a finding must support the specific claim in that finding.

- A referenced screenshot must show the relevant failed UI state: the error message, disabled/enabled CTA, selected/missing value, clipping, overlap, stale content, incorrect copy, modal state, or other visible condition being reported.
- Do not attach a generic step screenshot as finding evidence when the failure happened before or after that screenshot. Keep generic step screenshots in `$RUN_DIR/screenshots/`, not as the finding's `Evidence file`.
- If the failure is transient, capture the screen immediately before recovering, navigating away, retrying, or continuing the journey.
- If the claim has two states, such as before/after, entered value/error, selected value/submitted state, or semantic/screenshot mismatch, attach enough evidence to make the comparison clear.
- If only a stale, pre-action, post-recovery, or non-failing screenshot exists, do not mark `Visual confirmation: yes`. Either recapture the failed state, downgrade/rewrite the finding to the evidence actually available, or add `Evidence mismatch / needs recapture` in `Notes for triage`.
- Before writing `Evidence file`, read back or inspect the file and confirm it shows the observation described in `Observed`.
- Use screenshots for visual accessibility issues.
- **MUST for accessibility / UI-tree / semantic claims:** do a full, detailed read of the screen and save your notes under `audit/evidence/` while still on that screen — do not rely on chat memory, a quick navigation-focused look, or unsaved notes.
  - A quick navigation-focused look often misses labels, static text, roles, and structure. Reserve it for routine navigation, not a11y/UI-tree verification.
  - Save the detailed read as `"$RUN_DIR/audit/evidence/${SCREEN_ID}_a11y_<unix-timestamp>.txt"`.
  - If that read is still sparse / incomplete, look even more closely and save the fuller notes to the same evidence path.
  - For TalkBack / manual readout issues, also save notes as `evidence/<id>_talkback_$TS.txt`.
  - Reference the `.txt` path in the finding's `Evidence file` (comma-separate with any `.png` if both apply).
  - Do **not** write an `accessibility_candidate` (or `Evidence source: semantic` / `accessibility_tree` / `both`) without a saved detailed-read `.txt` evidence file.
- For accessibility findings, screenshots alone are not enough when the claim is about labels, roles, state, order, or missing semantics — the detailed-read `.txt` notes are required.



### Evidence Deduplication

Maintain one canonical screenshot per screen/state ID.

- If both a normal screenshot and a fallback screenshot (e.g. from a last-resort capture path) show the same state, keep the clearest image as canonical and skip the duplicate.
- Keep multiple screenshots for the same screen/state only when they show a meaningful difference, such as before/after, error/success, expanded/collapsed, or visual/accessibility comparison.
- Record skipped duplicates in `raw_findings.md` when useful.



### Visual UI vs Semantic Evidence

Classify each finding by evidence source:

- `visual_ui` — visible in the screenshot or user-facing UI.
- `semantic` — present only in the detailed screen-read notes, manual traversal notes, or semantic labels.
- `both` — visible in the UI and represented in the detailed screen-read or manual traversal evidence.

UI, copy, layout, and visual i18n claims require screenshot confirmation. Semantic-only strings, labels, order, state, or semantics should still be reported as accessibility candidates when suspicious, but they must not be described as visible UI defects.

Before appending a finding, do a cheap evidence sanity check:

- If the claim says visible UI is wrong, missing, stale, hidden, clipped, or misleading, inspect the screenshot evidence before writing the finding.
- If screenshot evidence contradicts semantic evidence, trust the screenshot for visual/UI claims and either do not record the visual issue or rewrite it as an accessibility candidate.
- If semantic evidence only exposes a field title, placeholder, hint, or label but the screenshot shows the selected/displayed value, do not report that as a visible placeholder/value bug. Report only the accessibility concern, for example "selected value is not exposed to assistive technology", and set `Evidence source: semantic` with `Visual confirmation: no`.
- If the screenshot was captured but not read back, do not use the finding title or observed text to make a visual claim. Mark visual confirmation as `no`, lower confidence as appropriate, and add `Needs screenshot review` in `Notes for triage`.
- When both screenshot and semantic evidence are available, check nearby elements in the detailed screen read before concluding that a selected value, state, error, or confirmation is missing. Mobile screen reads often expose label and value as separate elements.



### Raw Findings Format

Append entries to `raw_findings.md` as the audit progresses:

When a finding has visual, accessibility, screenshot, detailed screen-read, or file evidence, include the exact evidence filename in `Evidence file`. Use a relative path from `audit/raw_findings.md`, such as `evidence/S03_signup_error.png` or `evidence/S03_signup_a11y_1710000000.txt`. If multiple files are needed to support the claim, list them comma-separated. Accessibility / UI-tree / semantic findings **must** include a detailed screen-read `.txt` dump.

```
## Finding <ID> — <Short title>

- Type: functional_bug_candidate | accessibility_candidate | usability_friction_candidate | trust_conversion_candidate | content_copy_candidate | layout_visual_candidate
- Severity: Critical | High | Medium | Low
- Confidence: High | Medium | Low
- Evidence source: visual_ui | accessibility_tree | both
- Visual confirmation: yes | no
- Evidence file: evidence/<file>.png, evidence/<file>_a11y.txt
- Screen/app area: ...
- Device/platform: ...
- Journey/task: ...
- Duplicate evidence skipped: ...
- Steps to reach: ...
- Observed: ...
- Expected: ...
- User impact: ...
- Principle/guideline: ...
- Recommendation: ...
- Suggested UI improvement: ...
- Suggested copy improvement: ...
- Priority: Now | Next | Later
- Notes for triage: ...
```

Also append screen scores as screens are completed:

```
## Screen Score — <Screen/state>

- Learnability: N/10
- Efficiency: N/10
- Accessibility: N/10
- Visual clarity: N/10
- Navigation: N/10
- Error prevention: N/10
- Overall usability: N/10
- Rationale: ...
```



## Think-Aloud Evaluation

For each major step, briefly capture:

- What a user likely expects.
- What actually happens.
- Where hesitation or confusion may occur.
- Confusion rating from 1 to 5 when relevant:
  - 1: slight hesitation
  - 2: noticeable uncertainty
  - 3: user may pause or backtrack
  - 4: user may need help or abandon the step
  - 5: task likely fails



## Evaluation Frameworks

Use these lenses when forming findings:

- Nielsen's 10 Usability Heuristics
- WCAG 2.2 AA
- Cognitive load and information scent
- Hick's Law, Fitts's Law, Jakob's Law, Miller's Law, Law of Proximity, and Serial Position Effect
- Responsive/mobile usability
- Mobile information architecture and navigation discoverability
- Form usability and error prevention/recovery
- Microcopy clarity
- Interaction feedback and affordance clarity
- Trust, credibility, security, and privacy UX
- Conversion friction and abandonment risk
- Internationalization/localization risks where visible
- Company visual/UI standards via `ui-standards-audit`

Prefer capability-based personas over stereotypes. Consider:

- First-time visitor
- Returning user
- Power user
- Non-technical user
- iOS user
- Android user
- External keyboard user, where relevant
- Screen reader user, inferred from semantic and labeling issues where tooling allows
- User with reduced vision, motor precision, memory, or confidence with digital products
- User with slow internet or low patience
- User under stress or urgency



## Severity Rules

Use consistent severity definitions:

- Critical: Blocks a key task, creates likely abandonment, causes severe accessibility exclusion, risks user harm, or involves security/privacy trust failure.
- High: Major friction in a core journey, affects many users, significantly reduces conversion, or creates serious accessibility barriers.
- Medium: Noticeable confusion, inefficiency, inconsistency, or accessibility issue that users can work around.
- Low: Minor polish, wording, alignment, consistency, or delight issue with limited task impact.

Use confidence levels:

- High: directly observed and reproducible.
- Medium: strongly inferred from observed behavior or common assistive-technology behavior.
- Low: plausible risk that needs analytics, user testing, code inspection, or assistive-tech validation.



## Issue Requirements

Every issue must include:

- ID
- Title
- Severity
- Confidence
- Screen/app area
- Device/platform
- Persona(s) affected
- Journey/task
- Steps to reproduce
- Observed behavior
- Expected behavior
- User impact
- Violated principle or guideline
- Why this is problematic
- Screenshot reference, if available
- Recommendation
- Suggested UI improvement
- Suggested copy improvement
- Priority



## Screen Scoring

Score each reviewed screen or major app state from 1 to 10 for:

- Learnability
- Efficiency
- Accessibility
- Visual clarity
- Navigation
- Error prevention
- Overall usability

Use a short rationale for unusually low or high scores.

## Quality Bar

- Base findings on observed evidence, not generic advice.
- State limitations clearly.
- Prefer specific recommendations over vague guidance.
- Include likely user thoughts where helpful.
- Include copy suggestions only when wording is part of the problem.
- Use concise, actionable language.
- Do not mark an issue resolved unless the same task is retested after the fix and the issue no longer occurs.

