---
name: openspec-commands
description: >
  OpenSpec OPSX command catalog: Core Profile lifecycle (explore → propose →
  update → apply → sync → archive) plus Expanded Workflow commands (new,
  continue, ff, verify, bulk-archive) as part of normal agent workflow.
  Load before choosing any OpenSpec lifecycle step.
---

# OpenSpec commands

## Default Quick Path — Core Profile

Every OpenSpec-capable agent follows this lifecycle spine:

1. **Explore (optional)** — `/opsx:explore` — no artifacts; crystallize requirements.
2. **Propose** — `/opsx:propose [change-name]` — change folder + proposal/specs/design/tasks
   **or** Expanded planning (`/opsx:new` → `/opsx:continue` / `/opsx:ff`) when step-by-step
   control is a better fit (see Expanded Workflow below).
3. **Update (as needed)** — `/opsx:update [change-name]` — revise planning artifacts only (never code).
   → **Human gate:** spec-delta PR approval before Apply.
4. **Apply** — `/opsx:apply [change-name]` — implement from `tasks.md`; run tests; check off tasks.
5. **Verify (Expanded — use in workflow)** — `/opsx:verify` after Apply when checking code
   against planning artifacts (complements product Verifier; does not replace Sync → Archive).
6. **Sync** — `/opsx:sync` — merge delta into main `openspec/specs/`.
7. **Archive** — `/opsx:archive` (or `/opsx:bulk-archive` for many completed changes).

## Role ownership

| Role | Agent | Steps |
|------|-------|-------|
| Planner | `spec_agent` | Explore → Propose/Update (Core or Expanded planning). **Never Apply product code.** |
| Executor + Verifier | `spec_coder_agent` | Apply (only `openspec/changes/`) → Verify → Sync → Archive. **Never Propose/create a change or its spec.** |

## Build only from changes

Applies to every OpenSpec Apply (any product, any website):

1. List `openspec/changes/`.
2. Apply **only** features that have a change folder there.
3. Refuse freestyle features with no change.
4. **Never call `openspec_create_change` / `/opsx:propose` / `/opsx:new`** as an
   Executor — that is the Planner's tool. If the change folder or its spec is
   missing, incomplete, or looks wrong, stop and ask the Planner to
   propose/update it. Do not "fix" this by creating a new change with the same
   name — that scaffolds a fresh empty spec and destroys the one the Planner
   already wrote.

## After Apply (OpenSpec)

When implementation/verification is green:

1. Prefer **`/opsx:verify`** when confirming code matches planning artifacts.
2. **`/opsx:sync`** — merge delta specs into main `openspec/specs/`.
3. **`/opsx:archive`** (or **`/opsx:bulk-archive`** for multiple done changes).

Do not skip Sync or Archive. `/opsx:verify` does **not** replace Sync → Archive.
Sync **merges** the delta spec into `openspec/specs/` (preserving existing
content not mentioned in the delta); Archive **moves** the change folder into
`openspec/changes/archive/`. Neither step deletes a spec — if a spec ever
looks like it disappeared, check whether Sync ran before Archive, not whether
it needs recreating.
Website Executors also run product Verifier checks (Playwright / Vitest / browser) —
see skills `spec-based-coder` and `website-builder`.

## Expanded Workflow — use in your workflow

Expanded commands are **part of normal workflow**, not reserved for when the user
names them. Choose Expanded when it fits the task; use Core `/opsx:propose` when
a single-shot propose is enough. Enable via `openspec config profile` when the
project uses the expanded profile — still use these steps when they help even if
the user did not type the command names.

1. **Scaffold** — `/opsx:new [change-name]`
   Creates an empty change folder and metadata file, then you drive artifact
   generation (no auto-filled proposal/specs/design/tasks yet). Prefer this when
   you want review checkpoints between artifacts.

2. **Generate artifacts** — `/opsx:continue` **or** `/opsx:ff`
   - `/opsx:continue` — create planning artifacts **one at a time** based on
     dependencies (e.g. proposal first, then specs), so you (and the user) can
     review and edit each step.
   - `/opsx:ff` (fast-forward) — generate the **remaining** planning artifacts
     all at once when the direction is clear.

3. **Verify** — `/opsx:verify`
   After implementation, validate that the actual code matches the planning
   artifacts (completeness and correctness). Use this in the Apply → Sync path;
   complements Executor Verifier checks (Playwright / Vitest).

4. **Bulk archive** — `/opsx:bulk-archive`
   Clean up and archive **multiple** completed changes at once when several are
   done (vs single `/opsx:archive`).

Optional: `/opsx:onboard` when setting up OpenSpec in a project for the first time.

After Expanded planning finishes, continue with Core Apply → Verify → Sync → Archive
for implementation handoff (Planner still never Applies product code).

## Command → skill / tool / CLI

| Command | Lifecycle skill | FunctionTool / CLI |
|---------|-----------------|--------------------|
| `/opsx:explore` | `openspec-explore` | explore conversation; optional `openspec status` |
| `/opsx:propose` | `openspec-propose` | `openspec_create_change`, `openspec_get_instructions` |
| `/opsx:update` | (artifact edits) | filesystem tools; planning only |
| `/opsx:apply` | `openspec-apply-change` | `openspec_get_apply_instructions` + code tools |
| `/opsx:sync` | `openspec-sync-specs` | `openspec …` sync / sync skill |
| `/opsx:archive` | `openspec-archive-change` | validate + archive CLI |
| `/opsx:new` | (Expanded) | scaffold empty change; `openspec new` / instructions |
| `/opsx:continue` | (Expanded) | next artifact via `openspec_get_instructions` |
| `/opsx:ff` | (Expanded) | remaining artifacts via instructions loop |
| `/opsx:verify` | (Expanded) | validate code vs artifacts; `openspec validate` |
| `/opsx:bulk-archive` | (Expanded) | archive multiple changes |

Prefer dedicated OpenSpec FunctionTools; use allowlisted `run_command(["openspec", …])` only for unwrapped verbs (`doctor`, `context`, `workset`).

## Consumer notes

- **Planner:** OpenSpec tools need an explicit `/tmp` project path.
- **Executor:** list `openspec/changes/` first; refuse freestyle features; never create/overwrite a change's spec (Planner-only); Verify → Sync → Archive after green tests.
- **Expanded:** use proactively when step-by-step planning, verify, or bulk-archive fit; Core `/opsx:propose` remains fine for single-shot proposes.
- **Figma:** when planning or applying from a Figma frame URL, use the `figma_*` local tools for design context (do not invent UI from memory).
