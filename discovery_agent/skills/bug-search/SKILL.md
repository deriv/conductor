---
name: bug-search
description: >-
  Systematic bug hunt for discovery. Use when the user asks to find bugs,
  search for bugs, bug hunt, QA bug audit, report defects, or hunt for
  functional issues. Not for routine flow exploration unless bug-finding is
  the explicit goal. Captures all candidates in session artifacts; files
  GitHub issues only for P1-Urgent/P2-High verified bugs.
---

# Discovery Bug Search

## Objective

Dedicated bug-hunt lens for explicit find/search-bugs tasks. Be critical but fair.
Focus on defects that affect task completion, trust, accessibility exclusion, orders/auth
flows, and incorrect behavior — not a full usability polish report unless the issue
blocks those outcomes.

Evidence first. Do not invent bugs from assumptions about app internals. Keep the
requested journey moving; do not turn every screen into a multi-turn deep audit.

## When to load

Load **only** when the task explicitly asks to find/search bugs, run a bug hunt, or
similar. Do **not** load for normal checkout/signup/explore journeys.

Also load the platform skill before the first platform action:

- Web → `web-discovery`
- Native mobile (cloud real device) → `mobile-discovery`
- Mobile app product journeys → load any installed product journey skill(s) according to needs
- Mobile bughunt shared KB → also `quality-automation-knowledge`; read only
  `knowledge/usability/*` + `knowledge/bug-classification.md` from the
  `{QUALITY_AUTOMATION_REPO}` clone (not web surfaces/journeys/selectors). Load
  `mobile-usability-audit`, `ui-standards-audit`, and focused `ui-*` from
  SkillToolset.
- TestMu cloud scripted runs → `testmu-testing` (not this skill's primary path)
- Web app (any web surface, e.g. your-app.com) → also load `quality-automation-knowledge` and read
  `knowledge/` from the `{QUALITY_AUTOMATION_REPO}` clone (start with `surfaces.md`; use
  `bug-classification.md` for filing discipline, `usability/checks.md` for usability signals,
  `selectors/` + `journeys/` for flows). Load `ui-standards-audit` and focused
  `ui-*` from SkillToolset. Call `list_quality_automation_skills` and load any
  other matching pack under `skills/` from the synced mirror.
- Recurring full hunt / core journey walk / ranked C/H/M/L close for the
  release-review channel → also load `daily-bughunt` (path) and
  `usability-review` (Krug lens, same pass). This
  skill still owns the GitHub filing gate.

## PostHog / analytics signals (optional)

When the task mentions where users fail, drop-off, crashes, errors in analytics, or
PostHog: delegate to `product_analyst_agent` first, then **verify on the platform**
before filing. Unverified analytics signals → append as Low-confidence candidates in
`raw_findings.md` only — do not file GitHub issues from analytics alone.

## Override vs Section 5 (GitHub filing gate)

While this skill is active it **overrides** opportunistic “file every bug immediately”:

| Priority | Action |
|----------|--------|
| **P1-Urgent** or **P2-High** (verified) | Append to artifacts, then file GitHub issue(s) per Section 5 (duplicate check, dual-repo, `bug`/`product` labels, screenshots). Optional Section 5a auto-fix when enabled. |
| **P3-Normal** or **P4-Low** | Append to artifacts only. Do **not** file GitHub issues. List them in the final summary. |

Priority tiers are the standardized Bug Priority scale from Section 5 of the core prompt
(P1-Urgent / P2-High / P3-Normal / P4-Low). Legacy Critical/High/Medium/Low or Android
P0/P1/P2 wording maps 1:1 onto it — re-score with the current tier names before filing.

**Verified** means: reproduced (or clearly observed), evidence inspected, and the claim
matches the evidence file. Unverified P2-High/P1-Urgent stay in artifacts with
`Notes for triage: Needs verification` — do not file yet.

## Slack screenshots — confirmed bugs only

Post screenshots to Slack **only** for **confirmed, reproducible bugs** (verified findings
you are filing or listing as confirmed defects). When posting a confirmed bug to a
`#bughunt_*` channel, load the **`bughunt-post-format`** skill for the exact
root-post (screenshot + summary) / thread-reply (detail) shape — do not improvise.

- Set `reportToSlack: true` (or equivalent Slack upload) **only** on screenshots that
  evidence a confirmed bug — typically the same capture under `audit/evidence/` used for
  filing or the final bug report.
- Keep `reportToSlack: false` (default) for routine hunt screenshots: page loads, nav
  progress, “no finding” screens, unverified candidates, exploratory steps, and
  P3-Normal/P4-Low candidates that stay in artifacts only.
- Do **not** flood Slack with a step-by-step visual trail during a bug hunt. Local
  captures under `screenshots/` / `audit/evidence/` are enough for the session.
- TestMu cloud screenshots (from Automate/App Automate MCP tools) are auto-posted to
  the Slack thread when captured — this happens regardless of confidence. Do not re-post
  them yourself; only decide whether the captured image supports a confirmed bug (cite its
  `Saved to:` path in the finding) or is routine/unverified (leave it out of `raw_findings.md`
  evidence).

## Artifact workspace

Create the run tree under the **session workspace** (absolute path under
`/workspace/exec/<session>/…` — same prefix FS tools already allow):

```
<session_workspace>/bug-search/<run-slug>/
├── screenshots/
└── audit/
    ├── raw_findings.md
    ├── summary.md
    └── evidence/
```

- `<run-slug>` — short lowercase slug from the task (e.g. `home-checkout`, `android-signup`).
- Create dirs with `create_directory` if missing.
- Initialize `raw_findings.md` with a short header: date, scope/journey, platform, base URL
  or package when known.
- Routine step screenshots → `screenshots/`. Finding-specific evidence → `audit/evidence/`.
- Append candidates incrementally with `edit_file` / `write_file`. Do not hold the whole
  audit only in memory until the end.

## Screen observation bundle

For every newly reached screen or meaningful UI state (page, dialog, sheet, error,
loading, confirmation, keyboard-visible form, major expand/collapse):

1. Capture context: web `snapshot` + `screenshot` when useful; Android `screenshot` +
   `dump_ui` when useful.
2. Inspect the evidence **before** the next tap/type/swipe/navigate.
3. On unexpected UI (web): call `browser` `console` and note relevant errors before filing.
4. Append verified candidates to `raw_findings.md`, or a compact
   `inline audit: no reportable findings` screen note when useful.
5. Continue the journey.

Finding template, severity rubric, and evidence rules: see [finding-format.md](references/finding-format.md).

## Hunt checklist

Probe while exploring (adapt to the app; skip irrelevant items):

- Happy path breaks, wrong/stale data, silent failures
- Forms: validation, required fields, error recovery, submit when invalid/valid
- Auth, signup, OTP, session expiry
- Checkout and orders: item, order status, quantity display
- Empty, loading, error, offline, permission-denied states
- Navigation: dead links, wrong destinations, back/stack issues
- Mobile: tap targets, keyboard covering CTAs, clipped content (when in mobile viewport)
- Accessibility blockers: unlabeled controls, unreachable actions, missing error exposure
- Trust/privacy: misleading security copy, wrong account or total shown
- Web console / visible network failures when the UI looks wrong

Prefer capability-based personas (first-time, returning, screen-reader, low patience)
over stereotypes.

## GitHub filing (P1-Urgent / P2-High only)

After a verified P1-Urgent/P2-High candidate is in `raw_findings.md`:

1. `list_github_issues` with `state="all"` and a title-derived `search` (trust BUG FILING
   LEDGER if already searched this bug). Prefer keywords from the bug title, not a long sentence.
   Closed matches: `fetch_github_issue` and apply Section 5 (skip known non-issues; file
   regressions).
2. **Evidence gate:** call `create_github_issue` with `screenshot_paths` pointing at files under
   `audit/evidence/` (session paths are allowed) or Android/browser/TestMu `Saved to:` /
   `savePath` media paths. Do **not** file P1-Urgent/P2-High without `screenshot_paths` unless the finding
   documents `Limitation: no capture` (e.g. semantic-only dump_ui issue) — then note
   `filed without screenshot` under Notes for triage.
3. Issue body must include `Priority: P1-Urgent` or `Priority: P2-High` near the top. Follow
   Section 5 dual-repo, `bug`/`product` labels, and repro rules.
4. Record issue URL(s) on the finding under `Notes for triage` / `GitHub filed`.
5. Continue hunting — do not stop after the first filed bug unless the user asked for a
   single-bug look.

## End of run

1. Write/update `audit/summary.md` as a **rollup of `raw_findings.md` only** — do not invent
   new issues in the summary.
2. Report to the user:
   - Every filed bug's full GitHub issue URL (`html_url`, app fix + tracking when
     separate) — never reference a filed issue by number alone.
   - Count of deferred P3-Normal/P4-Low candidates (point at `raw_findings.md`)
   - Artifact path for the run
3. Do not mark a finding resolved unless retested after a fix and the issue no longer occurs.
