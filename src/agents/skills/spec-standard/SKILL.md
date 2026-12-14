---
name: spec-standard
description: Apply the ADLC spec standard (your-org/v1) from your-org/spec-directory. Use when authoring, converting, syncing, or citing specs; when a repo has no SPEC.md; when a PR touches watched source; or when choosing among spec-authoring, code-to-spec, and convert-spec.
---

# Spec standard (your-org/v1)

Company standard lives in `{SPEC_DIRECTORY_REPO}` (`docs/standard.md`).
This skill is the routing + grammar layer for Conductor agents. It does not
replace OpenSpec's change workflow (proposal / design / tasks / delta).

## Runtime

Clone `{SPEC_DIRECTORY_REPO}` into the session workspace (e.g.
`/tmp/spec-directory`) and treat that path as `$SPEC_TOOLS`. Read
`$SPEC_TOOLS/README.md`, `$SPEC_TOOLS/docs/standard.md`, and
`$SPEC_TOOLS/schema/frontmatter.schema.json` before drafting living specs.
Do not assume a sibling checkout.

If you have `run_command`, validate with the command in that README until
green. If you do not, follow the schema and grammar exactly and say in the
PR body that CI `spec-conformance` is the remaining gate.

## Which skill to load

| Situation | Skill |
|---|---|
| New feature from conversation / approved PRD + mockup | Existing pipeline (`prd-development` → `product-mockup` → `spec-authoring`), then this skill for living-spec shape |
| Repo has code but no spec | `code-to-spec` |
| Existing PRD / brief / team template / design doc | `convert-spec` |
| Syncing a delta into `openspec/specs/` | This skill + `openspec-sync-specs` |
| Implementing a behavior-changing PR | This skill (citation + drift) |

Never invent product behavior to fill a gap. Ambiguity stays an open
question or `status: draft`, not a guessed requirement.

## Living spec layout

- Root `SPEC.md` anchor (`<!-- spec-manifest v1 -->`) declaring
  `format: your-org/v1`, `spec_root: openspec/specs`, and `owner:` (GitHub
  user or team slug — ask, do not guess).
- Product spec: `openspec/specs/<product>/product.md` (`kind: product`).
- Capability spec: `openspec/specs/<capability>/spec.md` (`kind: capability`).
- One capability per file. Product specs MUST NOT contain
  `### Requirement:` blocks.
- Delta changes stay under `openspec/changes/<name>/` (OpenSpec). The
  living spec is the source of truth after sync.

### Product spec — required sections

`## Purpose`, `## Problem statement`, `## Users and roles`,
`## End-to-end workflow`, `## Domain model`, `## Capability map`.
Optional: State machine, Security and access, Constraints and risks,
Delivery plan, Open items.

### Capability spec — required sections

Non-empty `## Purpose` and at least one `### Requirement:` block.
Prefer `## Scope`, `## Workflow context`, `## Data and contracts` when
the source has them.

## Requirement grammar

```markdown
### Requirement: Two-Factor Authentication
The system MUST require a second factor during login for accounts flagged high-risk.

#### Scenario: OTP required
- GIVEN a user with 2FA enabled
- WHEN the user submits valid credentials
- THEN an OTP challenge is presented
```

1. RFC-2119 keyword (MUST / SHALL / SHOULD / MAY) in the first sentence.
2. At least one `#### Scenario:` with non-empty `- GIVEN`, `- WHEN`,
   `- THEN` in that order. Extra conditions use `- AND`.
3. Heading is the stable requirement ID. Renaming is a MODIFIED change.
4. No vague terms (appropriate, fast, quickly, robust, seamless,
   intuitive, properly, efficient, reasonable, user-friendly, as needed).
5. Facts are referenced, never restated: `{fact:id}` only when it
   resolves. Unregistered values stay inline with
   `<!-- fact-candidate: fact:<proposed.id> = <value> (file:line) -->`
   and a `FACT-CANDIDATES.md` row. Do not invent fact IDs.

Keep HTML `<!-- req:REQ-... -->` IDs if a change already uses them;
the heading is still the standard identifier.

## Frontmatter (mandatory on living specs)

Capability:

```yaml
---
kind: capability
spec_standard: your-org/v1
product: <product-id>
capability: <capability>
owner: <github-user-or-team-slug>
status: draft | active | deprecated
lifecycle: spec-to-code | code-to-spec
fidelity: authored | generated | reviewed | verified
tech_standard: <id>@<version>
fact_refs: []
---
```

`code-to-spec` also requires `last_verified: "<YYYY-MM-DD>"`.
`tech_standard` must exist in the tech-standards index, or
`unclassified@0` plus a DISCREPANCIES.md note. Ask for `owner`.
On sync, preserve existing frontmatter; add it only when creating a
new living spec or when the file has none.

Product frontmatter uses `kind: product` and omits `capability`.

## Pull request citation

Every behavior-changing PR that touches watched source (`openspec/watch.yaml`,
default `src/**`) MUST name the capability requirement headings in the
body:

```
Requirements: Two-Factor Authentication, Session Expiry
```

If the repo has no watch file yet, still cite the requirements you
implemented. Do not change watched source without a spec-path change
when the repo is `your-org/v1` (code/spec drift).

## Anti-patterns

Aspirational "what it should do" in a code-to-spec run · README-only
claims · invented fact IDs · multi-capability spec files · requirements
inside a product spec · vague terms · silent omission during convert ·
skipping the validator when `run_command` is available.
