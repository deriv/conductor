---
name: quality-automation-knowledge
description: >-
  Read knowledge/ and discover skills/ in {QUALITY_AUTOMATION_REPO} for user
  journeys, usability/UI checks, selector maps, surface map, bug
  classification, and vendored QA skill packs (Playwright, Mailisk, script
  runner, …). Load before any your-app.com inquiry — bug hunts, journey flows,
  usability/a11y checks, or Playwright work on your-org/quality-automation.
  Also load for **mobile-app bughunts**, but then read only non-web knowledge
  paths (usability/*, bug-classification.md) — not surfaces/journeys/selectors.
  UI/UX packs (`ui-standards-audit`, `ui-*`, `mobile-usability-audit`) are
  SkillToolset skills on this agent.
---

# Quality-automation knowledge base

The `{QUALITY_AUTOMATION_REPO}` clone ships a curated **`knowledge/`** tree —
user journeys, usability checks, verified selectors, and bug-triage policy —
plus other vendored Agent Skills under **`skills/`**.
**Read knowledge from the clone** (not from memory) before driving flows, hunting bugs,
or writing specs for your-app.com / your-app.com surfaces. Load the UI/UX packs via
SkillToolset (`ui-standards-audit`, `ui-*`, and on native hunts `mobile-usability-audit`)
— do not wait for a clone to apply them. Mobile-app hunts reuse the **shared**
usability + bug-classification docs plus those same SkillToolset packs.

## When to load

Load **before** the first platform action when the task involves any of:

- Bug hunt / QA audit on the web app (public pages and authenticated app, e.g. your-app.com)
- User-journey flows (signup, checkout, plans, transfer, …)
- Usability or accessibility checks (interaction/state, WCAG smoke)
- Selector authoring or healing for website / web-app surfaces
- Playwright / Mailisk / QA script-runner conventions from the clone's skill packs
- Work in the `{QUALITY_AUTOMATION_REPO}` clone
- **Mobile-app bughunt** (with `mobile-discovery` and any installed product
  journey skills) — for shared usability principles/checks,
  bug-classification, plus SkillToolset `ui-standards-audit` / `ui-*` /
  `mobile-usability-audit` only

Also load `web-discovery` (browser) or `testmu-testing` (cloud) for web
platform mechanics; for native App Automate load `mobile-discovery`. This skill is
**product / shared QA knowledge**, not browser or device-driver protocol.

For weekday full hunts, also load org-skills **`daily-bughunt`** (path) and
**`usability-review`** (Slack hunt close / trunk-test *report*). The clone's
`knowledge/usability/` catalogue stays the product-specific check list.

Independent Quality Validator / EXPLORE: do **not** load `usability-review`
or read `skills/ui-*` on that path. `knowledge/` surfaces/journeys are a
checklist to cover, not a ceiling.

## Where to read

### 1. Repository skills (`skills/`) — prefer the synced mirror

A background process keeps a local mirror of `{QUALITY_AUTOMATION_REPO}`'s `skills/`
tree. Prefer these tools (**no clone required**, progressive disclosure):

1. **`list_quality_automation_skills()`** — frontmatter only (name + description),
   including nested packs such as `skills/playwright-skills/playwright/`.
2. If a listed skill matches the task, **`load_quality_automation_skill(skill_name)`**
   for that one skill's full `SKILL.md`.
3. If the instructions reference a resource file,
   **`load_quality_automation_skill_resource(skill_name, resource_path)`**
   for that file only (e.g. `resources/02-page-object-model.md`).

If the mirror is not ready yet, fall back after
`clone_repository("https://github.com/{QUALITY_AUTOMATION_REPO}.git")` to
`list_repository_skills` / `load_repository_skill` /
`load_repository_skill_resource` on the clone path. Do **not** bulk-
`read_text_file` every file under `skills/`.

### 2. Knowledge base (`knowledge/`) — from the clone

After `clone_repository("https://github.com/{QUALITY_AUTOMATION_REPO}.git")`,
use `read_text_file` on paths under `<clone>/knowledge/`. UI/UX packs are
already on this agent's SkillToolset — load those skills; do not
`read_text_file` them from the clone. For Independent Quality Validator
**domain checks**, read `<clone>/skills/quality-validator/SKILL.md` (run
owner) and `<clone>/skills/quality-checks/SKILL.md` (workers; rulebooks
under `references/domains/`). Do **not** load `skills/ui-*` on that path.

### Web / your-app.com (full tree)

| Path | Use for |
|------|---------|
| `knowledge/surfaces.md` | **Start here** — which product lives at which URL, auth requirements, verified entry points |
| `knowledge/journeys/_conventions.md` | Shared journey rules (test identity, OTP scrub, verification tags, safety) — **read before any journey file** |
| `knowledge/journeys/*.md` | User-journey runbooks (signup, checkout, transfer, …) |
| `knowledge/usability/README.md` | Usability KB index — read first for usability work |
| `knowledge/usability/principles.md` | Low-noise discipline + org-specific usability philosophy |
| `knowledge/usability/checks.md` | Deterministic usability/a11y check catalogue (what to observe, evidence to record) |
| `knowledge/selectors/README.md` | Selector-map conventions (verified-live vs candidate) |
| `knowledge/selectors/*.md` | Per-surface selectors (`website-nav`, `web-app-auth`, `web-app-checkout`, …) |
| `knowledge/bug-classification.md` | Bug-hunt severity/categories — what to file vs defer (load for `bug-search` tasks) |

Skim `surfaces.md` + the relevant journey/selector/usability files for the task
scope; do not read the entire tree unless the user asked for full coverage.

### Bug hunts — UI/UX skill packs (SkillToolset)

On **every bug hunt** (web and native mobile), after the `knowledge/` reads above,
load these skills from **this agent's SkillToolset** (`list_skills` /
`load_skill`). Do not load Mailisk, Maestro, or other quality-automation packs
unless the task names them (those stay on the synced mirror).

| Skill | Use for |
|------|---------|
| `ui-standards-audit` | Always-on visual QA checklist; load first |
| `ui-visual-hierarchy` | Hierarchy, emphasis, scan order |
| `ui-layout-spacing` | Spacing, alignment, density |
| `ui-typography` | Type scale, readability, truncation |
| `ui-color-contrast` | Contrast, colour as the only signal |
| `ui-components-states` | Default / hover / disabled / error / empty states |
| `ui-consistency-sweep` | Cross-screen pattern drift |
| `ui-depth-separation` | Elevation, overlays, stacking |
| `ui-imagery-icons` | Icons, imagery, decorative vs actionable |
| `mobile-usability-audit` | Native hunts — always-on mobile usability lens |

### Mobile-app bughunt (non-web subset only)

Read **only**:

| Path | Use for |
|------|---------|
| `knowledge/usability/README.md` | Index — read first |
| `knowledge/usability/principles.md` | Shared usability philosophy / low-noise discipline |
| `knowledge/usability/checks.md` | Check catalogue — prefer mobile-relevant signals (tap targets, dead ends, a11y, trust/copy); skip DOM/Playwright-only rows |
| `knowledge/bug-classification.md` | Filing discipline with `bug-search` |
| SkillToolset `ui-*` / `mobile-usability-audit` | Same UI/UX packs as the table above |

**Do not** use `knowledge/surfaces.md`, `knowledge/journeys/`, or `knowledge/selectors/`
as instructions for native real-device exploration — those are web URL/DOM knowledge. Mobile
product journeys: load any installed product journey skill(s) according to needs.

## How to apply

### User journeys

1. Read `journeys/_conventions.md`, then the journey file for the flow (e.g.
   `journeys/signup.md`, `journeys/transfer.md`).
2. Follow step order and success criteria from the runbook; respect **verification
   tags** on each step:
   - **[verified-live YYYY-MM-DD]** — authoritative
   - **[unverified — needs test account]** — hypothesis; confirm live before relying
   - **[stale — legacy skill]** — re-verify before use
3. Do not copy legacy wrong paths (e.g. `app.your-app.com`, homepage "Create free
   account" for signup) — `surfaces.md` and `_conventions.md` document corrections.

### Usability testing

1. Read `usability/README.md` → `principles.md` → relevant rows in `checks.md`.
2. During exploration or spec authoring, apply the **evidence rule**: record
   concrete signals (computed styles, rects, durations, selectors) — never
   "looks bad" without measurable evidence.
3. Use check dispositions from `checks.md`: Run 1 interaction/state checks are
   gating signals; Run 2 a11y is audit (non-gating); subjective UX stays
   advisory unless it blocks task completion.
4. Cross-origin iframes (e.g. embedded third-party order or widget frames) are out of scope for DOM
   usability checks unless the task explicitly targets them.

### Selector knowledge

1. Read `selectors/README.md`, then the surface file matching the page under test
   (e.g. `selectors/website-nav.md` for your-app.com marketing nav).
2. **Verified-live** selectors in `knowledge/selectors/` are authoritative.
   **Candidate** home-app POM selectors are hypotheses — confirm with `browser_tool`
   snapshot or `fetch_snapshot` before writing specs; do not bulk-copy unverified
   `data-testid`s.
3. Prefer stable `data-testid`, then role+accessible-name, then text — per README
   convention.

### Bug hunts

When `bug-search` is also loaded, read `bug-classification.md` for filing
discipline (functional vs usability_design, auto-PR eligibility, false-alarm
exclusions). Align severity with that policy before filing GitHub issues.
Also load the UI/UX SkillToolset skills in the table above and apply those
checks when judging visual / interaction defects.

When authoring Playwright specs that record findings via a shared `Category`
(or similar) type in the target repo (e.g. `tests/lib/kit/types.ts`), **reuse
an existing literal first**. Do not invent a new category string per spec —
that forces a type-edit every run. Extend the shared type only when no existing
value fits.

## Maintenance note

When live UI drifts from a `[verified-live]` entry, note the drift in findings
and prefer fresh snapshot evidence over stale KB text. The KB is a starting
point — the browser is the tie-breaker.
