---
name: buildwright
description: >
  Use when the target repository has BuildWright (`.buildwright/` and/or `AGENTS.md`).
  Guides issue-to-PR to follow committed BuildWright command/steering/framework files for
  plan, implement, verify, and persona review — without invoking slash commands or `/bw-ship`.
---

# BuildWright for Issue-to-PR

BuildWright is a **markdown workflow** committed in the target repo. It is not a shell
program that issue-to-PR “runs”. Do **not** try to execute `/bw-plan`, `/bw-work`, or
similar via `run_command`. Read the files and follow them with your existing tools.

Current command surface (Buildwright v0.0.18+): `bw-plan`, `bw-work`, `bw-verify`,
`bw-ship`, `bw-analyse`. Ignore legacy Substack names (`bw-new-feature`, `bw-claw`,
`bw-quick`, claws).

## Detect

After clone, treat the repo as BuildWright-enabled when **any** of these exist:

- `.buildwright/` (especially `commands/` and `steering/`)
- `AGENTS.md` that references BuildWright / `.buildwright`

If none exist, unload this skill from consideration and continue with the normal
issue-to-PR flow.

## Load (progressive)

Read only what you need for the current phase:

1. `AGENTS.md` (canonical agent instructions for the service)
2. All `.buildwright/steering/*.md` — `philosophy.md` first when present (shipped default);
   then lazy `tech.md` / `product.md` and any org extras (`quality-gates.md`, etc.)
3. All `.buildwright/framework/*.md` when present (autonomy, capability, findings,
   tasks-to-issues) — Buildwright-owned behaviour
4. All `.buildwright/codebase/*.md` when present (`STACK.md`, `ARCHITECTURE.md`,
   `CONVENTIONS.md`, `CONCERNS.md`) — prefer these before broad code scanning
5. The matching command file under `.buildwright/commands/`:
   - plan / research → `bw-plan.md`
   - implement → `bw-work.md`
   - validate → `bw-verify.md`
   - brownfield context missing → `bw-analyse.md` only if needed
6. Before push/PR: `.buildwright/agents/security-engineer.md` and
   `staff-engineer.md` (apply to the diff; do not invoke `/bw-ship`)

Skip generated dirs (`.claude/`, `.opencode/`, `.cursor/rules/`, synced `.agents/skills/bw-*`) —
they are often gitignored; prefer committed `.buildwright/` sources.

## Phase map (keep OpenSpec approval)

| BuildWright intent | What you do in issue-to-PR |
|--------------------|----------------------------|
| `/bw-plan` | Research + draft plan; still create an OpenSpec change (`openspec/changes/<name>/proposal.md` + `tasks.md`) and wait for approval when interactive. For larger/unclear work, read or write `docs/specs/[feature]-research.md` / `docs/specs/[feature]-spec.md` when `bw-plan`/`bw-work` require them — OpenSpec remains the approval artifact |
| `/bw-work` | After approval: Red → Green → Refactor for behavior changes; docs-as-done; verify gates; then security + staff engineer personas from `.buildwright/agents/` — all per `bw-work.md` + steering |
| `/bw-verify` | Command Discovery via `tech.md` / `bw-verify.md`: typecheck → lint → test → build; SKIP unavailable gates — do not hardcode `make` |
| `/bw-ship` | **Never for release** — you already push the branch and open the PR. Quality half (security + staff review) is covered under `/bw-work` above |
| `/bw-analyse` | Only when `.buildwright/codebase/` is missing and needed for a safe fix |

OpenSpec remains the plan-artifact + approval gate (approve intent). BuildWright supplies
**discipline** (TDD, steering, docs, verify, persona review).

### Issue-to-PR overrides (do not follow these BW bits)

- Do **not** create forge issues via `tasks-to-issues.md` — you already have a GitHub issue.
- Do **not** open `[FAILED]`-prefixed PRs per `autonomy.md` unattended failure handling —
  use issue-to-PR failure reporting instead.
- Do **not** replace the issue-to-PR push/PR loop with BuildWright’s ship release step.

## Hard rules

- Prefer steering + codebase docs over inventing architecture for Go services from
  `service-template`.
- Documentation is part of done: before verify, update affected README/docs/examples/API
  docs/CHANGELOG; if none apply, state why in the final report.
- When you defer a staging-vs-production decision or spot an upstream-better fix, record it
  per `.buildwright/framework/findings.md` (report-upstream / before-production) into the
  project’s known location for that class when one exists or the convention applies.
- Prefer reading committed `.buildwright/` files over installing tooling. When setup/sync is
  needed, `run_command` may use: `npm install buildwright`, `npx buildwright init|sync|update`,
  `buildwright init|sync|update`. Prefer `buildwright sync` over `make sync` or
  `bash .buildwright/scripts/sync-agents.sh`. Do **not** invoke slash commands
  (`/bw-plan`, `/bw-work`, …) or `/bw-ship` via the shell.
- Sync and archive the OpenSpec change (`openspec/changes/<name>/` → `openspec/changes/archive/`)
  before pushing — it is committed together with the code fix.
- Do not replace the issue-to-PR review/PR loop with BuildWright’s ship flow.
