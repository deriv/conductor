---
name: prd-development
description: Expand a raw product brief into a structured, intent-scoped PRD (problem, users, value, success metrics, out-of-scope; detailed requirements deferred to the spec). Step 2 of the authoring pipeline, before product-mockup.
type: workflow
inputs: a raw product brief (Slack message, doc, or brief.md)
outputs: brief.md — a structured PRD in the change folder (openspec/changes/<change>/brief.md)
best_for: turning stakeholder intent into a reviewable PRD that feeds the mockup and the spec draft
source: self-contained; structure inspired by deanpeters/Product-Manager-Skills
---

# PRD development

## When to use

Step 2 of the authoring pipeline (brief → **PRD** → mockup → spec draft): after brief intake,
before `product-mockup`. Produces the PRD the mockup and the spec draft build on.

## The rule: intent, not implementation

A PRD states **WHAT problem and WHY**, at intent scope. It is **not** the spec — testable
requirements (SHALL / scenarios / REQ-IDs) belong in the OpenSpec spec, and stack, endpoints, and
schemas belong in `design.md`. If a line dictates *how* it is built, it is in the wrong document.

## Output contract

- **One file**, `brief.md`, in the change folder (`openspec/changes/<change>/brief.md`).
- Five sections, in order: **Problem · Users · Value · Success metrics · Out of scope**.
- Kept short. If it reads like a requirements list, that content belongs in the spec.

## Steps

1. **Read the brief.** Pull the raw intent (Slack / doc). Note what is asked and what is assumed.
2. **Problem.** One or two sentences: the user problem and why it matters now. No solution yet.
3. **Users.** Who has this problem (the primary user or segment), and the trigger or context.
4. **Value.** What changes for the user and the business if we ship it.
5. **Success metrics.** 1–3 **measurable** outcomes (a number, or a clear yes/no) — not activity.
6. **Out of scope.** What this change explicitly does *not* do — the guardrail against scope creep.
7. **Self-check, then write `brief.md`.** No implementation detail; every metric is measurable; a
   reviewer could approve or reject on intent alone.

## Definition of done

A short `brief.md` in the change folder with the five sections; measurable success metrics; zero
implementation detail; reviewable as pure intent — it feeds `product-mockup` next.
