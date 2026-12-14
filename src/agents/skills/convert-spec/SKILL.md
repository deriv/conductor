---
name: convert-spec
description: Convert an existing specification document — a team template (e.g. the regional-markets 5-pillar template), PRD, brief, or design doc — into a conformant spec (your-org/v1) without losing information. Use when asked to "convert this spec/PRD/brief to the standard", "migrate our template", or "make this doc conformant". Produces openspec/specs/<product>/product.md plus openspec/specs/<capability>/spec.md at lifecycle spec-to-code, fidelity authored, plus CONVERSION-NOTES.md, validated green through the gate.
---

# convert-spec — migrate an existing document into the standard

Sourced from `{SPEC_DIRECTORY_REPO}` `skills/convert-spec`. Load
`spec-standard` first.

## Runtime in Conductor

Clone `{SPEC_DIRECTORY_REPO}` into the session workspace (e.g.
`/tmp/spec-directory`) and treat that path as `$SPEC_TOOLS`. Do not
assume a sibling checkout. Read `$SPEC_TOOLS/README.md` before starting.
If you have `run_command`, validate with the command in that README
until green. If you do not, follow the schema and grammar exactly and
state in the PR body that CI `spec-conformance` is the remaining gate.

You are converting authored intent, so the output is `lifecycle: spec-to-code`,
`fidelity: authored`. The governing rule is: **the data must not be lost.** Every substantive statement
in the source lands somewhere — a requirement, a scenario, a profile
reference, a fact candidate, or an explicit entry in `CONVERSION-NOTES.md`
saying what was dropped and why. Silent omission is the only failure mode
worse than bad grammar.

## Shared setup

Read `$SPEC_TOOLS/README.md` before starting.
It owns repo setup, reference-data configuration, validation commands and CI
access. Use its greenfield starter and merge configuration into existing files.

## Example invocation

Make the source files available in your product checkout. For a scanned PDF,
extract its text if the agent cannot read it. Keep the original for comparison.

> Use convert-spec to convert `docs/source/product.pdf` and
> `docs/source/product.md` into your-org/v1 specs.
> Product: `<product-name>`. Owner: `<github-team-slug>`.
> Tech standard: `<registered-id>@<version>`.
> SPEC_TOOLS=`/tmp/spec-directory`.
> TECH_STANDARDS_INDEX=`/tmp/tech-standards-directory/tech-standards.json`.

If the sources disagree, record the conflict for review. After conversion,
keep them as provenance rather than maintaining a second living spec.

## Mapping table

| Source material | Destination |
|---|---|
| Overview / problem / goals / users | Product spec `## Purpose`, `## Problem statement`, `## Users and roles` |
| End-to-end workflow / five-stage pipeline | Product spec `## End-to-end workflow` |
| State machine | Product spec `## State machine` |
| Domain model / data model | Product spec `## Domain model` |
| Tech stack sections (GKE, Okta, Cloudflare, layers…) | `tech_standard:` ref — look up a profile in `$TECH_STANDARDS_INDEX`; propose missing profiles in tech-standards-directory |
| Functional requirements / user stories | Capability spec `### Requirement:` blocks — one behavior each, RFC-2119 first sentence |
| Acceptance criteria / QA cases | Capability spec `#### Scenario:` GIVEN/WHEN/THEN under the matching requirement |
| Security / access requirements | Product spec `## Security and access` or the owning capability's requirements |
| Hardcoded business values (limits, caps, regions) | Registry lookup → `{fact:id}` if it resolves; else inline + fact-candidate comment + `FACT-CANDIDATES.md` row |
| Marketing / audience / messaging content | Product spec `## Positioning` note or positioning workstream handoff; set `positioning_ref` if a master exists |
| Timelines, staffing, sprint plans | Product spec `## Delivery plan` (explicitly non-normative) |
| Diagrams / links | Keep as links in prose — never paste copies (directory principle) |

## Process

1. **Parse the source completely** and build a coverage checklist — every
   heading and every substantive sentence gets a destination from the table.
2. **Write the product spec first** (`kind: product`) with all PRD-level
   context: Purpose, Problem statement, Users and roles, End-to-end
   workflow, Domain model, Capability map, and any State machine / Security /
   Constraints / Delivery sections present in the source.
3. **Write capability specs** (`kind: capability`) per the grammar
   (Standard §3.1): stable requirement headings, keyword-first sentences, at
   least one scenario per requirement, no vague terms. Where the source
   states a requirement with no acceptance criteria, derive the minimal
   scenario its wording implies and mark it
   `<!-- derived: no acceptance criteria in source -->`.
4. **Ambiguity rule:** never invent behavior to fill a gap. If the source is
   ambiguous or self-contradictory, set frontmatter `status: draft`, list the
   open questions at the top of CONVERSION-NOTES.md, and say so in the PR —
   a draft that asks is worth more than an active spec that guesses.
5. **Frontmatter** validated against the schema: `kind` set per file,
   `lifecycle: spec-to-code`, `fidelity: authored`, real `owner` user or team slug
   (ask, don't guess).
6. **Validate until green:** run the command in `$SPEC_TOOLS/README.md`
   against the target repo when `run_command` is available. Fix every failed check.

7. **Deliver** a PR: `SPEC.md`, watch configuration, CODEOWNERS, workflow caller,
   product spec, capability spec(s), CONVERSION-NOTES.md (coverage checklist with
   destinations, dropped items with reasons, open questions), a link to any proposed tech-standard change, FACT-CANDIDATES.md if applicable. Title:
   `spec(convert): <capability> from <source doc>`.

**Product specs never contain `### Requirement:` blocks** — behavior the PRD
states lands in a capability spec, with the product spec's capability map
pointing at it (spec completeness enforces both).

## Definition of done

- [ ] All applicable checks pass, including spec completeness and reference resolution —
      or CI is named as the remaining gate when no command runner is available
- [ ] Product spec carries the full PRD-level context
- [ ] Coverage checklist complete — every source statement has a destination
- [ ] Nothing dropped silently; positioning content handed off, not deleted
- [ ] Ambiguities surfaced as `status: draft` + questions, not resolved by fiat
