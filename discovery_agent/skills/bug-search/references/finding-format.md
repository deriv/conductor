# Bug Search — Finding Format and Evidence Rules

Read this when writing or verifying candidates. Keep `SKILL.md` for workflow; this file
for templates and quality bars.

## Priority

Standardized **Bug Priority** scale (see discovery_agent core prompt Section 5 — Bug
Reporting — for the full descriptions and resolution times):

- **P1 - Urgent** — Blocks a key task, likely abandonment, severe a11y exclusion, user harm,
  or security/privacy trust failure. (legacy: Critical / P0)
- **P2 - High** — Major friction on a core journey, wrong order or auth behavior, serious a11y
  barrier, or high conversion risk. (legacy: High / P1)
- **P3 - Normal** — Noticeable confusion or defect users can work around. (legacy: Medium / P2)
- **P4 - Low** — Minor polish, wording, alignment; limited task impact. (legacy: Low)

## Confidence

- **High** — Directly observed and reproducible.
- **Medium** — Strongly inferred from observed behavior.
- **Low** — Plausible risk; needs more evidence or assistive-tech validation.

## Evidence source

- `visual_ui` — Visible in screenshot / user-facing UI.
- `semantic` — Snapshot, `dump_ui`, or TalkBack/manual notes only.
- `both` — Visible and represented in semantic evidence.

UI/layout/copy claims need screenshot confirmation. Semantic-only label/state issues are
accessibility candidates — do not describe them as visible UI defects.

## Evidence quality

- Evidence must support the **specific** claim. Do not attach a generic step screenshot
  when the failure was before/after that frame.
- Transient failures: capture the failed state **before** recovering or navigating away.
- Before/after or value/error claims: attach enough files to compare.
- Before writing `Evidence file`, inspect the file and confirm it shows `Observed`.
- If the right verification is missing, capture it now. If it cannot be verified quickly,
  do not write it as a finding (or mark visual confirmation `no` and lower confidence).
- Screenshot vs semantic conflict: trust the screenshot for visual claims; rewrite as
  accessibility-only when the UI is correct but semantics are wrong.
- Journey screenshots stay in `screenshots/`. Copy or recapture failing states into
  `audit/evidence/` before referencing them from a finding.

## Raw finding block

Append to `audit/raw_findings.md`. Use relative paths from that file
(e.g. `evidence/S03_signup_error.png`).

```
## Finding <ID> — <Short title>

- Type: functional_bug_candidate | accessibility_candidate | usability_friction_candidate | trust_conversion_candidate | content_copy_candidate | layout_visual_candidate
- Priority: P1-Urgent | P2-High | P3-Normal | P4-Low
- Confidence: High | Medium | Low
- Evidence source: visual_ui | semantic | both
- Visual confirmation: yes | no
- Evidence file: evidence/<file>.png
- Screen/app area: ...
- Device/platform: ...
- Journey/task: ...
- Persona(s) affected: ...
- Steps to reach: ...
- Observed: ...
- Expected: ...
- User impact: ...
- Principle/guideline: ...
- Recommendation: ...
- Suggested UI improvement: ...
- Suggested copy improvement: ...
- Priority: Now | Next | Later
- GitHub filed: no | <url(s)>
- Notes for triage: ...
```

IDs: `F01`, `F02`, … in discovery order. Do not deduplicate, merge, or suppress
suspicious candidates in `raw_findings.md`.

## Screen note (optional)

```
## Screen note — <Screen/state>

- inline audit: no reportable findings
- Context: <url or Foreground / package>
```

## Screen score / think-aloud

**Skip unless the user explicitly asks for UX scoring.** Do not add Screen Score or
think-aloud blocks during a normal bug hunt — they dilute Critical findings.

When requested:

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

Think-aloud (major steps, only if requested): expected vs actual; hesitation; confusion 1–5.

## Summary rollup (`audit/summary.md`)

```
# Bug search summary — <run-slug>

- Scope: ...
- Platform: ...
- Candidates total: N
- Filed (P1-Urgent/P2-High): N — list URLs
- Deferred (P3-Normal/P4-Low): N — list finding IDs
- Limitations: ...
```

## Quality bar

- Base findings on observed evidence, not generic advice.
- Prefer specific recommendations over vague guidance.
- Include copy suggestions only when wording is part of the problem.
- State limitations clearly.
