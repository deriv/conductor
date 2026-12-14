---
name: web-quality-verify
description: >-
  Verify one spec-driven change end to end against its deployed preview: measure
  performance, check usability on changed routes, and decide whether
  the merged OpenSpec change was actually implemented (tasks.md complete, every
  requirement + scenario satisfied) and, for a website feature, that it works on
  the preview. Files GitHub issues only for confirmed bugs outside the spec
  scope; implementation mismatches go only to the implementation PR as
  REQUEST_CHANGES. Load when the run says VERIFY mode, when asked to verify an
  implementation PR / a spec against a preview deployment, or when invoked by the
  `verifier` workflow in your-org/quality-automation. Not for open-ended bug hunts —
  use `bug-search` / `daily-bughunt` for those.
---

# Verify a spec-driven change

A change came through the loop **issue → feature PR with spec → implementation +
archive on the same branch**, and that feature PR is now deployed to a preview URL.
Decide whether it is correct,
usable, and fast — **whether it still matches the spec that was approved**, and
**whether a website feature is actually implemented on the preview**. A complete
spec tally without driving the preview is not a pass for a website feature.

You are given: the preview URL, the input repository (**the fix repo** — file
out-of-spec bugs there, never implementation mismatches), the source issue, the
spec PR, the implementation PR, and the OpenSpec change path. Everything is in
your run prompt.

## Load order

1. This skill.
2. **`feature-verification`** — checkpoint 2 (feature-verify) only. Coverage
   matrix, contract conformance, cross-PR consistency, wholeness. This run's
   filing + trailer contract (below) overrides that skill's "open a gap-task PR /
   open a new OpenSpec change" verdicts: report coverage gaps and spec-defects
   as implementation mismatches in the report so the verifier can
   `REQUEST_CHANGES` on the implementation PR. Do not file them as GitHub
   issues. Do not open a `tasks.md` PR or a new OpenSpec change from this run.
   Skip checkpoint 1 (plan-verify) — that is the spec agent's job.
3. **`usability-review`** — Krug lens on the in-scope routes, same pass as
   functional checks. Behaviour not taste; heuristics in that skill's
   `references/heuristics.md`. UX severity stays on this lens; filing uses this run's
   out-of-spec vs mismatch table below.
4. **`ui-standards-audit`** — visual/design checklist; load focused `ui-*`
   sub-skills for hierarchy, spacing, type, contrast, states, and consistency.
5. **`quality-automation-knowledge`** — the usability check catalogue, bug
   classification policy, and finding thresholds (see
   [Grading](#grading-use-the-repos-thresholds-not-your-own)).
6. **`web-discovery`** before your first `browser` action.
7. **`playwright-core`** + **`playwright-generator`** only when you need a scripted
   repro or a perf measurement the tools above cannot give you.

## Scope discipline

Verify **this change**, not the whole app. Derive the routes and behaviours in scope
from the OpenSpec change and the implementation PR diff — a pre-existing bug on an
unrelated page is out of scope for this run (mention it in the report, do not file it).

Do not fix anything in the input repo. Do not push, branch, or open a PR against the
input repo. This run files GitHub issues only for confirmed bugs **outside the spec
scope**; implementation mismatches stay on the implementation PR as
`REQUEST_CHANGES`. The fix path for filed issues is a separate workflow. The only
exception is the central QA journey repository explicitly named in the run prompt:
its durable user-journey coverage is part of verification and must be delivered as a
reviewable PR, never as a direct push to `main`.

## Where findings go

Classify every confirmed finding before you file anything:

| Kind | What it is | Where it goes |
|---|---|---|
| **Implementation mismatch** | The approved spec is not met: `tasks.md` incomplete, a requirement/scenario `partial`/`missing`, feature-verify coverage/contract/wholeness gap, spec-defect, or a website feature missing/broken on the preview relative to the spec | The implementation PR only. Put the evidence in the report (requirement, scenario, spec path, screenshot or file cite). `SPEC-MATCH: MISMATCH` and/or `FEATURE-IMPLEMENTED: NO` make the verifier `REQUEST_CHANGES`. **Do not** call `create_github_issue`. |
| **Out-of-spec bug** | A confirmed product defect the spec does not require or forbid — usability, a11y, pagespeed, console/pageerror/network, broken links, pre-existing defects on in-scope routes | One GitHub issue per problem in the fix repo (procedure below). |

A silent no-op on a primary action **the spec requires** is a mismatch (PR only). The
same silent no-op on a control the spec never mentioned is an out-of-spec bug (file
an issue). A slow LCP is an out-of-spec bug even on an in-scope route, unless the
spec itself set that performance budget.

## Protected previews

The run prompt tells you whether the preview is protected.

**Vercel Deployment Protection.** Send the bypass secret as the
`x-vercel-protection-bypass` **header** to `browser` and
`run_playwright_script` via `extraHTTPHeaders`.

**Cloudflare Access.** This is not Vercel. Access does **not** honor a query
string (`?x-vercel-protection-bypass=…` or any other URL param). You never
handle the service token: the `browser` tool and performance tools inject
`CF-Access-Client-Id` / `CF-Access-Client-Secret` automatically for domains
registered in `CF_ACCESS_DOMAIN_MAP` (server environment only).
In `run_playwright_script` runs the resolved headers arrive as JSON in the
`PERF_EXTRA_HTTP_HEADERS` env var — apply them as `extraHTTPHeaders` on the
browser context and never print them. If a preview still returns 403, report
that its domain is missing from `CF_ACCESS_DOMAIN_MAP`; do not work around
the gate.

Access headers get you past the gate; they do not log the user in. Reuse the
historical quality-check baseline for comparison; measure the current preview. Do not turn Access off on the preview.

The secret / token is sensitive. Never put it in an issue body, a screenshot, or
your report; quote the **clean** preview URL in all of those.

If the preview is unreachable (404/401 on every route **after** the automatic
Access headers or the Vercel bypass are in place), stop: file nothing, and report that
the deployment — not the change — is the problem.

## Playbook

```
Progress:
- [ ] 1. Reachability — load the preview; confirm the routes the change touches render
- [ ] 2. OpenSpec intactness — consume the runner's deterministic structure/tasks
      precheck, then verify every requirement/scenario against code or the preview
- [ ] 3. Feature-verify — `feature-verification` checkpoint 2 (coverage matrix, contracts, wholeness)
- [ ] 4. Usability — in-scope routes via `usability-review`, `ui-standards-audit`,
      and the quality-automation check catalogue
- [ ] 5. Pagespeed — measure current changed routes; compare with the source baseline
- [ ] 6. Classify findings — mismatches stay in the report (PR REQUEST_CHANGES);
      out-of-spec bugs get one deduped GitHub issue each in the fix repo
- [ ] 7. Report a verdict per check, every mismatch (for the implementation PR
      review), every filed issue URL, plus the SPEC-MATCH and
      FEATURE-IMPLEMENTED trailers the verifier review reads
```

Steps 2-5 are all required — a clean pagespeed run is not a pass on its own.

After completing each checkpoint, emit one concise line before the next tool call:
`VERIFY-FACT: <reachability|openspec|feature|usability|pagespeed> | <PASS|FAIL|BLOCKED|N/A> | <exact evidence>`.
These lines are copied into a durable context ledger, so include stable URLs, paths,
requirement/scenario names, and measured values; never include secrets or credentials.
Do not use this ledger as a substitute for the final coverage matrix and verdict trailers.

### Central user-journey coverage

The source/product repository retains **depth**: its unit, component, integration, and
source-local Playwright tests validate the changed code and are run in Step 2. It does
not own the full customer journey. When the run prompt supplies a central QA repository,
website/experience, and destination directory, that configured repository owns the
thin, durable end-to-end journey instead.

For every browser-observable scenario added or materially changed by this spec:

1. Decide whether it is a durable user journey. Ignore internal implementation detail
   already covered by source-local tests; do not duplicate those tests centrally.
2. Clone the central QA repository and read its `AGENTS.md`, `docs/POSITIONING.md`, the
   relevant `knowledge/` runbook and selector map before editing. Its issue-first and
   non-destructive-order rules apply.
3. Add or amend the journey only in the prompt's destination directory. Do not create a
   folder named after the source repository and do not combine websites in one spec.
   The destination mapping is authoritative (example layout): `tests/static/` for
   marketing pages, `tests/journeys/client/` for authenticated web-app journeys, and
   `tests/journeys/partners/` for partner-portal journeys. A new independent website gets
   its own experience folder only with its first journey.
4. Create the detailed QA issue required by that repository if one does not already
   track this coverage, then create/update a branch and PR in the central QA repository.
   Link it to the source issue, spec PR, implementation PR, and preview. Never push to
   `main`; run the focused QA test and typecheck where the environment permits.
5. In a report-only run, do not create the issue, branch, commit, or PR. State the
   proposed test path and why it would be added instead.

Report the central QA issue/PR URL and exact test path. If no durable journey is
needed, say why; a source-repo Playwright script alone is never that reason.

### 1. Reachability

Load the preview and each route the change touches. Capture a screenshot of each. A
route that 404s or renders an error boundary is a **P1** finding on its own.

### 2. OpenSpec intactness (the spec-vs-code check)

The runner supplies a deterministic precheck for directory presence, required
artifacts, completed task checkboxes, and requirement/scenario structure. Treat
a passing result as reusable only for its recorded implementation SHA. If the
head changed, or the precheck was skipped/unavailable, perform all structural
checks below. If evidence is inaccessible, report BLOCKED and SPEC-MATCH: MISMATCH.
A failed precheck returns a mismatch without starting this agent.

For a passing precheck at the current revision, inspect the implementation diff/files
needed to map requirements to reality. The archived spec and implementation are on the feature
PR branch together.

Read `openspec/changes/<change>/` and check, in order:

| Check | Verdict when it fails |
|---|---|
| The change directory exists (or is under `changes/archive/<change>/` with `specs/` updated) | P1 — the merged spec is not present in the implementation branch |
| `proposal.md` and at least one `specs/<capability>/spec.md` exist | P1 — the delta is incomplete |
| **Every `tasks.md` checkbox is ticked** (`- [x] N.N …`) | P2 — list the unticked items verbatim in the issue |
| Each `specs/<capability>/spec.md` parses into `### Requirement:` blocks, each with at least one `#### Scenario:` | P2 — a requirement with no scenario cannot be verified |

Then verify **each requirement** against reality. A spec delta reads:

```markdown
### Requirement: <what the system SHALL do>

#### Scenario: <name>

- **WHEN** <trigger>
- **THEN** <observable outcome>
```

For every scenario, decide how it is observable and check it that way:

- **Browser-observable** (a rendered state, a navigation, a validation message): drive
  it on the preview with `browser` and screenshot the result. Prefer this — it is
  evidence a reviewer can see.
- **Code-observable** (a header, a config value, an API contract, an internal
  invariant): read the implementation PR diff and the files it touches.

Record one verdict per requirement:

| Verdict | Meaning |
|---|---|
| `satisfied` | Every scenario holds, with evidence |
| `partial` | Some scenarios hold, others do not — name which |
| `missing` | No implementation found for this requirement |

`partial` and `missing` are **P2** by default, **P1** when the requirement covers
something a user cannot work around. Cite file paths (and line numbers where you can)
or attach the screenshot that contradicts the scenario. These are implementation
mismatches — put them in the report, do not file GitHub issues. Do not mark a
requirement `missing` because you could not find it quickly — search the diff and
the repo first; "I did not find it" and "it is not there" are different claims, and
only the second one is a mismatch.

Finally, run the target repo's own gates when its `package.json` has them —
`typecheck`, `test`, `build` — via the repo clone. A failing gate on the
implementation branch is a **P1** implementation mismatch (report it; do not file
an issue).

### 3. Feature-verify (`feature-verification` checkpoint 2)

After the per-requirement table, assemble the **feature as a whole** — the OpenSpec
intactness check above is not this. Follow `feature-verification` checkpoint 2:

1. **Coverage matrix:** every REQ-ID → claiming PR(s) → verifying journey/scenario →
   status. An unclaimed or unverified requirement fails even if the implementation
   PR is green.
2. **Contract conformance:** when `design.md` names contracts, the provider matches
   them and every consumer is on the same pinned ref. Skip with an explicit reason
   when this change has no contracts.
3. **Cross-PR consistency:** naming, error shapes, auth scopes across the spec PR
   and implementation PR (and any other child PRs you can resolve from the issue).
4. **Wholeness:** note missing work the checklist does not encode; do not silently
   invent new requirements.
5. **Spec-defect:** implementation revealed the spec wrong or incomplete → report
   it as an implementation mismatch (do not file a GitHub issue; do not open a
   new OpenSpec change from this run).

An unclaimed / unverified REQ-ID is `SPEC-MATCH: MISMATCH`. Include the coverage
matrix in the report.

### 4. Usability

Follow **`usability-review`** on the in-scope routes (same pass as functional
checks — not a separate design critique). Load **`ui-standards-audit`** and
relevant `ui-*` sub-skills for visual/design defects. Then apply the check
catalogue from `quality-automation-knowledge` (`knowledge/usability/`). At
minimum:

- **Interaction/state** — after a primary action, something observable must change. A
  silent no-op is a bug.
- **Disabled-but-inviting** — controls that look tappable and do nothing.
- **Console / pageerror / network** — capture them; they are their own findings, never
  folded into a usability one.
- **Accessibility smoke** — keyboard reach on new interactive elements, visible focus,
  and text that survives zoom/reflow.
- **Broken links** introduced by the change.

Intentional design differences are not bugs. Neither is an opinion about the design —
file what is broken, slow, or unusable, **when it is outside the spec**. If the
failure is that a spec scenario does not hold, it is a mismatch, not an issue.

### 5. Pagespeed

Run `performance_tool` Lighthouse and Web Vitals on the changed primary route,
for mobile and desktop, and on any route with an explicit performance acceptance
criterion. Use the source issue measurements as historical comparison evidence.
Reuse a result only if its build SHA/deployment, route, device, authentication,
and measurement configuration match the current verification. Otherwise remeasure.
Report the current score, LCP, CLS, TBT and opportunities separately from baseline.
A missing or blocked measurement cannot satisfy a performance requirement.

For Vercel protection, when performance tools cannot set the bypass header, use
`?x-vercel-protection-bypass=<secret>&x-vercel-set-bypass-cookie=true` on the URL
sent to the tool; redact it from reports. For Cloudflare Access, pass the service
token pair as `http_headers`. Never put Cloudflare credentials in a URL.

### Grading: use the repo's thresholds, not your own

Do not invent pass marks. Read them from the `your-org/quality-automation` clone,
which is the single source of truth:

| Signal | Source |
|---|---|
| LCP / INP / CLS budgets | `config/thresholds.yml` → `web_vitals` |
| Lighthouse performance score | `config/pagespeed.yml` → `min_perf_score` (green ≥ 90, amber ≥ 50) |
| Action/latency budgets by kind | `config/thresholds.yml` |
| What counts as a bug vs an opinion | `knowledge/bug-classification.md` |

Green → not a finding. Amber → a finding, usually P3. Red → P2 or P1 by user impact.

## Filing issues

**Implementation mismatches are not GitHub issues.** Put them in the report. The
verifier maps `SPEC-MATCH: MISMATCH` / `FEATURE-IMPLEMENTED: NO` to a
`REQUEST_CHANGES` review on the implementation PR. Calling `create_github_issue`
for a spec gap duplicates the source issue and can re-enter issue-to-spec.

File GitHub issues **only** for confirmed **out-of-spec** bugs. Follow the standard
bug-filing procedure in your core instructions (Section 5) exactly — repository
resolution, duplicate check, title format, priority, repro steps, screenshots,
`bug` + `product:<slug>` labels, and the dual-issue rule (app fix issue in the fix
repo, tracking issue in the tracking repo when they differ). The **fix repo is the
input repository named in your run prompt**.

Verify-mode additions on top of that procedure:

1. **Label** every issue `qa:verifier` and `builder` in addition to the
   standard labels. `qa:verifier` marks verify-run output; `builder` triggers
   the builder to pick up the issue and fix it — omit `builder` and the fix
   will not start. Create missing labels with `create_github_label` if
   `list_github_labels` shows them missing.
2. **Back-link block** — include these lines in every issue body:

   ```
   Found by: Conductor web-quality verify run
   Source issue: <owner/repo>#<n>
   Spec PR: <url>
   Implementation PR: <url>
   Preview: <clean preview URL, no bypass parameters>
   ```

3. **Dedupe is mandatory** — `list_github_issues` with `state="all"` before each filing.
   An open duplicate means: do not file, report the existing URL. A closed duplicate:
   `fetch_github_issue` first — skip if closed as not-a-bug / intended / won't-fix;
   file (note the closed URL) if it was fixed and still reproduces. Re-running the
   verifier on the same change must not create a second issue.
4. **One issue per out-of-spec problem.** Never batch. A slow LCP and a console error
   are two issues. An unimplemented requirement is **not** an issue — it is a mismatch
   in the report.

For each mismatch in the report, name the requirement and the scenario that failed,
quoted from the spec delta, plus the spec file path. A reviewer must be able to see
which approved requirement is not met without opening the preview.

Confirm before you file an out-of-spec bug: reproduce each candidate at least twice.
A one-off timeout or a flaky network error is not a bug — say so in the report
instead.

## Report

Before you end the turn, call `record_builder_pipeline_stage` with the source
issue (`repository`, `issue_number`), `stage=verifier`, the spec/implementation
PR URLs when you have them, and every out-of-spec GitHub issue URL you filed
in `artifact_urls`. Also pass the final trailer values as `spec_match`
(`COMPLETE` or `MISMATCH`) and `feature_implemented` (`YES`, `NO`, or `N/A`).
That writes both the run and its verdict onto the builder dashboard so a later
"Verify" click does not start a duplicate run. Skip this call when the run prompt
says it is a GitHub Actions verifier / web-quality-check-dispatch workflow — the
runner parses the same trailers and records the stage.

The report **is** the implementation PR review body. Lead with **Result** —
a Check Verdicts table — before any summary, metadata, or narrative. Use
**✓** for pass and **✗** for not pass (findings / fail / mismatch). Do not
write PASS/FAIL in the verdict column. End the turn with:

1. `### Check Verdicts` first: `pagespeed`, `usability`, `openspec`,
   `feature-verify` (and any other check you ran) → ✓ / ✗ / — (skipped, with
   the reason if skipped).

   ```
   ### Check Verdicts

   | Check | Verdict | Details |
   |---|---|---|
   | OpenSpec Intactness | ✓ | tasks.md complete; all scenarios satisfied |
   | Feature-Verify (CP2) | ✓ | coverage matrix complete |
   | Preview Verification | ✓ | driven on the deployed preview |
   | Usability | ✓ | no in-scope friction |
   | Pagespeed | ✗ | LCP over budget — out-of-spec issue filed |
   ```
2. The per-requirement OpenSpec table (`satisfied` / `partial` / `missing`) and the
   coverage matrix from feature-verify.
3. **Implementation mismatches** — every spec gap, quoted requirement/scenario, spec
   path, and evidence. This section is what the `REQUEST_CHANGES` review shows. If
   there are none, say so explicitly.
4. Every out-of-spec GitHub issue you filed, with its URL — or an explicit statement
   that you filed none. A clean spec match with no out-of-spec bugs is "the change
   verified clean"; a mismatch with no filed issues is **not** clean.
5. Anything you could not check, and why. An unverified area stated plainly is worth
   more than a silent gap.
6. Exactly two machine-readable trailers the verifier maps to a COMMENT
   review on the implementation PR. The App cannot APPROVE or REQUEST_CHANGES
   a PR it authored; the comment body still carries the pass/fail verdict.
   A missing trailer means **no review** — do not omit them.

```
SPEC-MATCH: COMPLETE
FEATURE-IMPLEMENTED: YES
```

or `SPEC-MATCH: MISMATCH` when any requirement/scenario is missing, partial, or
contradicts the spec, `tasks.md` is incomplete, or feature-verify finds an
unclaimed / unverified REQ-ID. That trailer **is** the request-changes signal —
do not also open a GitHub issue for the same gap.

`FEATURE-IMPLEMENTED` is a **separate** criterion from the spec tally:

| Value | When |
|---|---|
| `YES` | This is a website feature (any browser-observable requirement/scenario): you drove the deployed preview and the feature is present and works. |
| `NO` | Website feature: missing or broken on the preview. A paper tally of the spec is not enough. This is a mismatch, not a GitHub issue. |
| `N/A` | Only when the change has no website/UI surface (backend, docs, infra). Never `N/A` if any scenario is browser-observable. |
