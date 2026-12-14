---
name: code-to-spec
description: Reverse-engineer a conformant spec (your-org/v1) from an existing repository that has no spec. Use when asked to "create a spec for this project/repo", "convert this codebase to spec", "onboard this repo to the spec directory", or when running the code-to-spec migration on a legacy repo. Produces a root SPEC.md anchor, product and capability specs at fidelity generated, plus FACT-CANDIDATES.md and DISCREPANCIES.md, validated green through all spec checks before delivery.
---

# code-to-spec — reverse-engineer a spec from an existing repo

Sourced from `{SPEC_DIRECTORY_REPO}` `skills/code-to-spec`. Load
`spec-standard` first.

## Runtime in Conductor

Clone `{SPEC_DIRECTORY_REPO}` into the session workspace (e.g.
`/tmp/spec-directory`) and treat that path as `$SPEC_TOOLS`. Do not
assume a sibling checkout. Read `$SPEC_TOOLS/README.md` before starting.
If you have `run_command`, validate with the command in that README
until green. If you do not, follow the schema and grammar exactly and
state in the PR body that CI `spec-conformance` is the remaining gate.

You are converting a repository into its ADLC spec. The spec describes what
the system **does today** — never what it should do, never what the README
claims without code evidence. Output fidelity is always `generated`; humans
promote it later (Standard §6).

## Shared setup

Read `$SPEC_TOOLS/README.md` before starting.
It owns repo setup, reference-data configuration, validation commands and CI
access. Use its greenfield starter and merge configuration into existing files.

## Non-negotiables

1. **Evidence or absence.** Every requirement carries evidence (file:line or a
   test) gathered during inventory. Behavior you cannot verify does not become
   a requirement — it goes to the change proposal's open questions.
2. **Describe, don't repair.** Bugs, contradictions, and dead code are logged
   in `DISCREPANCIES.md`, never silently "fixed" in the spec.
3. **Facts: resolve or candidate, never invent.** A `{fact:...}` reference may
   only be written if it resolves in the registry. Unregistered business
   values stay inline at fidelity `generated`, annotated
   `<!-- fact-candidate: fact:<proposed.id> = <value> (file:line) -->` and
   listed in `FACT-CANDIDATES.md`. Swapping candidates to refs is a condition
   of promotion to `reviewed`.
4. **Grammar is law.** RFC-2119 keyword in each requirement's first sentence;
   at least one GIVEN/WHEN/THEN scenario per requirement; stable requirement
   headings; no vague terms (the linter's list: appropriate, fast, quickly,
   robust, seamless, intuitive, properly, efficient, reasonable,
   user-friendly, as needed, etc).
5. **Never bypass the gate.** You are done only when the validator is green
   or, without a command runner, the artifacts match the schema and the PR
   states that CI will run the gate.

## Process

### 1 · Inventory
Read, in this order of trust: tests → route handlers / entry points /
validation logic → configuration → database schema/migrations → README.
Build a behavior list: `observable behavior · trigger · outcome · evidence`.
Tests are executable scenarios — mine them first. README claims must be
confirmed in code before use; unconfirmed claims go to DISCREPANCIES.md as
`doc-vs-code`.

### 2 · Split into product and capabilities
Group behaviors into capabilities — stable business nouns (checkout,
onboarding, notifications), not modules or sprints. One capability spec
per capability at `openspec/specs/<capability>/spec.md` with
`kind: capability`. Always write a product spec at
`openspec/specs/<product>/product.md` with `kind: product` (spec completeness requires one
per product namespace; for thin repos it may be short, but every required
section must be non-empty) carrying
Purpose, Problem statement, Users and roles, End-to-end workflow, Domain model,
and Capability map as far as
code and README evidence supports. Never mix capabilities in one file.

### 3 · Draft requirements
For each behavior group write:

    ### Requirement: <Stable name — what, not how>
    The system MUST <observable behavior> ...

    #### Scenario: <named case>
    - GIVEN <verified precondition>
    - WHEN <trigger>
    - THEN <verified outcome>

Derive scenarios from real tests where they exist (cite the test in a trailing
HTML comment). Quantify everything a vague word tempts you toward: "within 5
seconds", not "fast".

### 4 · Facts pass
For every hardcoded business value (limits, thresholds, region lists):
query the registry. Exists → replace with `{fact:id}` and add to
frontmatter `fact_refs`. Doesn't exist → keep the literal, add the
fact-candidate comment, append a row to `FACT-CANDIDATES.md`:
`| proposed id | value | provenance (file:line) | notes |`.
Do not put technical constants (timeouts, retry counts, buffer sizes) in the
registry — those are spec or profile material, not business facts.

### 5 · Frontmatter
Fill every required field against `$SPEC_TOOLS/schema/frontmatter.schema.json`:
`lifecycle: code-to-spec`, `fidelity: generated`, `last_verified: "<YYYY-MM-DD>"`,
`owner:` the repo's owning user or team slug (ask if unknown — do not guess),
`tech_standard:` a registered profile in `$TECH_STANDARDS_INDEX` or
`unclassified@0` plus a DISCREPANCIES.md entry proposing a real profile.

### 6 · Validate until green
Run the validation command in `$SPEC_TOOLS/README.md` against the target repo
when `run_command` is available.
Fix every failed check; do not weaken validation to obtain a passing result.

### 7 · Deliver
Also create `openspec/watch.yaml` if absent (default `watched: ["src/**"]`).
Open a PR titled `spec(code-to-spec): <capability>` containing the spec(s),
`SPEC.md`, `FACT-CANDIDATES.md`, `DISCREPANCIES.md`, watch.yaml,
CODEOWNERS and the workflow caller. PR body: one
paragraph of coverage summary + the validator's green output (or the note
that CI will run the gate). Tag the owning
team and the fact-candidates list for registry intake.

## Definition of done

- [ ] All applicable checks pass, including reference resolution — or CI is
      named as the remaining gate when no command runner is available
- [ ] Product spec present for every product namespace
- [ ] Every requirement evidenced; scenarios trace to tests where tests exist
- [ ] Zero unresolved `{fact:}` refs; all candidates logged
- [ ] `fidelity: generated` — no self-promotion
- [ ] DISCREPANCIES.md present (empty is a valid, explicit result)

**Product specs never contain `### Requirement:` blocks** — normative
behavior lives only in capability specs; spec completeness blocks the leak. Keep the
capability map in sync with the capability specs you write; spec completeness checks both
directions.

## Anti-patterns (instant rejection)

Aspirational requirements · README-only claims · invented fact IDs ·
multi-capability spec files · vague terms · fidelity above `generated` ·
"fixing" observed behavior in the spec · skipping the validator when a
command runner is available.
