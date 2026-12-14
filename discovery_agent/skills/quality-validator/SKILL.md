---
name: quality-validator
description: >-
  Host adapter for Independent Quality Validator runs. Load in EXPLORE /
  web-quality-check. Clone quality-automation once, fan out with
  spawn_quality_checks_worker (cap 3), collect as each finishes, compile,
  label, file that group. Host supplies GitHub labels and browser tools.
  Not for spec-driven VERIFY (use web-quality-verify).
---

# Quality validator — host (discovery_agent)

The **run owner, workers, rulebooks, and assist scripts** live in
`{QUALITY_AUTOMATION_REPO}`. This skill only tells **this** agent how to load
that pack and what this host adds.

## Load the pack

1. `clone_repository("https://github.com/{QUALITY_AUTOMATION_REPO}.git")` **once**
   if you do not already have that clone (same clone as
   `quality-automation-knowledge`). Pass that directory as `clone_path` on
   every spawn. Workers do not clone.
2. `read_text_file` `<clone>/skills/quality-validator/SKILL.md` and
   **follow it**. Isolation groups:
   `<clone>/skills/quality-validator/references/applicability.md`
   (read before fan-out). If that file is missing, use the isolation table
   in `<clone>/skills/quality-checks/SKILL.md` (perf/CWV × shaping, visual ×
   locale, A11Y every-state × one screenshot, two accounts).
3. Call `spawn_quality_checks_worker` once per isolation group. At most three
   workers run at once (the tool queues). Each spawn returns immediately
   (`status: running`, `spawn_id`). Then loop `collect_quality_checks_worker`
   (omit `spawn_id` to take the first finished group). Compile and **file that
   group’s determinate defects** before waiting for the rest. Repeat until
   `remaining` is 0, then report. Do not compile a spawn that is still
   running. Workers read `<clone>/skills/quality-checks/SKILL.md`,
   `references/observation-contract.md`, and **only** in-scope
   `references/domains/<slug>.md`. Do not `load_skill` those catalogues.

   Args: `run_id`, `isolation_group` (`W1`/`W2`/`W3`/`W4`), `domains`
   (filenames or pack prefixes: `USAB,VIS` or `usability,visual`),
   `starting_url`, `clone_path`, optional `walk_recipe`, `worker_prompt`.
   Put the pack child prompt + that group's addendum in `worker_prompt`.
   Optional: a few surface/journey **names** from the clone's `knowledge/`
   (floor only). Do not browse to build that list. Do not paste hrefs.
   Do not invent `surfaces` or a nested `request`. Workers walk the site.

Do **not** act as the quality-checks worker in this session while
`spawn_quality_checks_worker` is available. If that tool is missing, run
isolation groups sequentially here (measurement only; still no mid-walk
filing; same `skip_reason` rule as workers). Do not file mid-walk. After
each group’s compile, **file** that group’s determinate defects using the
labels below.

Open the starting URL **once** to confirm it loads. If it does not,
stop, file nothing, and report that the deployment is the problem. Do
not map surfaces, click around, or probe L10N. Infer template from the
Task/URL (unsure → `static_site` spawn set). **L10N (W4) is default on**
unless the Task says otherwise.

## This host also

1. `web-discovery` **only** if `spawn_quality_checks_worker` is missing
   and you must measure sequentially here. When spawn is available, do
   not load it to explore.
2. `quality-automation-knowledge` for org `knowledge/` **names** to
   paste as an optional floor in `worker_prompt` (read files; do not
   walk the site). Skip `skills/ui-*` on this path. Skip the knowledge
   tree if the site is not an org property; still load the **pack**
   above.
3. `bug-search` for hunt methodology. This run files confirmed P1–P3
   **after that group’s compile** (P4 stays in the report) — overrides that
   skill’s P1/P2-only gate. Do **not** wait for every worker before filing
   the first blocking group. Do **not** load `usability-review` on this path.
4. `playwright-core` / `playwright-generator` only for a scripted repro or
   a measurement the browser tool cannot give. No Phases 1–5 unless the
   Task asks for test generation.

Do **not** load `web-quality-verify` in EXPLORE.

Capabilities this host provides: `spawn_quality_checks_worker`,
`collect_quality_checks_worker`, `browser_tool` (including `axe_scan`), `performance_tool`
(`lighthouse_audit`, `web_vitals`, …). If a check needs one of these and
it failed, `inconclusive` — not a pass.

Compile: an in-scope parent id with no observation is undercoverage
(`inconclusive`), not a pass. A skip observation with `skip_reason` is
enough — do not invent a per-page checklist. Join p75 per pack Compile
(rank `round(0.75 × n)` per cell, not the max). A domain with no
determinate observation on a surface is not a pass for that domain.

## Filing (host policy)

Follow the pack for observations and labels. **After** a group’s collect
and compile, this host files every determinate finding (`auto` /
`heuristic` / `assist` / `manual` / `research`) from **that group**. Copy
`kind` from the observation (`bug` / `ux-improvement`). Do **not**
re-judge from the screenshot. Missing `kind` → `ux-improvement`. Other
workers may still be running. Dedupe before each filing. After the last
collect, compile leftover undercoverage across groups (missing ids are
`inconclusive`, not a pass).

Do **not** file: site-wide `noindex` / `Disallow: /` on a **staging**
origin (intentional; report only); inconclusive / unsupported /
not_applicable; cookie/consent chrome as a competing primary
(USAB-008 / USAB-026); axe `color-contrast` on brand primary fill or
brand primary text (`brand_primary_pair`, A11Y-003); sticky/fixed nav
covering a heading during scroll when the user can scroll it fully
into view (RESP-003 / RESP-004). P4 stays in the report. Other SEO
on staging still files. Skip a domain only if the Task says so.

On every filed issue: `qa:quality-check` + `qa:<level>` (`qa:auto` /
`qa:heuristic` / `qa:assist` / `qa:manual` / `qa:research`) plus
`product:<slug>`. Stamp `kind` as GitHub labels: `bug` when
`kind=bug`; `ux-improvement` when `kind=ux-improvement` (**no** `bug`
label on UX items). Do **not** add `builder`. Do **not** dispatch
issue-to-spec / auto-fix. Downstream fix agents should implement only
`bug`, not `ux-improvement`. Dedupe with `list_github_issues`
(`state="all"`). Open duplicate → reuse URL, do not file. Closed
duplicate → `fetch_github_issue` first: skip if closed as not-a-bug /
intended / won't-fix; file (and note the closed URL) if it was fixed
and still reproduces; skip if fixed and gone; file with a note if the
close reason is unclear. Quote the clean URL (no bypass params).
Reproduce twice.

Stop before placing a live order. Mailisk test data only.
