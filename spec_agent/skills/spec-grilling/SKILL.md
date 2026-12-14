---
name: spec-grilling
description: Grill the user with one bounded, consolidated round of clarifying questions before creating a new OpenSpec change, so the spec is built on answered requirements instead of assumptions. Step 0 of the authoring pipeline, before prd-development. Skip entirely for unattended/CI runs.
type: workflow
inputs: the user's raw request/ask (plus anything already answered during Explore)
outputs: a confirmed discovery summary (problem, goals, non-goals, actors, flows, edge cases, constraints, acceptance) that feeds prd-development
best_for: turning a vague or under-specified ask into enough grounded context to author a PRD and spec without guessing
source: self-contained
---

# Spec grilling

## When to use

Step 0 of the authoring pipeline (**grilling** → `prd-development` → mockup → spec
draft): before any new OpenSpec change where the request is underspecified. This is
the Planner's discovery pass — it produces no artifact by itself, only a confirmed
summary that `prd-development` builds on next.

**Skip entirely when:**
- The user's request (or Explore history) already answers most of the 8 categories
  below — reuse those answers, don't re-ask.
- The current run's own instructions say this is unattended/CI (e.g. "do not ask
  discovery questions", `ISSUE_TO_PR_CI_MODE`) — no one is present to answer. Use the
  ask itself as discovery input and record gaps as TBD/open questions instead. In
  practice you will never see this skill listed at all in an unattended run:
  `spec_agent.tools.tool_manager.get_agent_tools()` checks `is_ci_mode()` and removes
  `spec-grilling` from the toolset before the agent starts — this is a code-level
  guarantee, not just a prompt instruction to ignore it.
- The user explicitly says to use your best judgment or skip questions.

## The 8 categories

A fixed checklist. Only ask about categories that are actually missing or ambiguous:

1. **Problem** — what & why now
2. **Goals**
3. **Non-goals / out of scope**
4. **Actors** — who is involved
5. **Flows** — primary path + key alternates
6. **Edge cases**
7. **Constraints** — technical, business, compliance
8. **Acceptance criteria** — how we'll know it's done

## Steps

1. Check the skip conditions above first. If any apply, skip this skill and proceed
   with reasonable assumptions recorded as TBDs.
2. Scan what's already known (the ask itself, prior Explore conversation) and mark
   each of the 8 categories answered or unanswered.
3. Ask **one consolidated batch** via the `AskUserQuestion` tool covering only the
   unanswered categories. Never re-ask something already given.
4. If the answers leave a category still materially unclear, ask **at most one**
   follow-up batch — never a third round.
5. Play back a short structured summary of all 8 categories, then explicitly ask:
   "Shall I proceed to create the change?" Wait for confirmation before handing off
   to `prd-development` / `openspec_create_change`.
6. Anything still unresolved after the follow-up becomes a recorded TBD/open question
   in the eventual proposal or design doc — never stall indefinitely waiting for it.

## Guardrails

- Never run this under unattended CI — the model will not receive an answer.
- Cap at 2 rounds total (one consolidated batch + at most one follow-up).
- Don't ask about categories the user already answered.
- A "just proceed" / "use your judgment" from the user ends questioning immediately.
- This produces a confirmed discovery summary, not an artifact file — `prd-development`
  writes `brief.md` next.

## Definition of done

The user has confirmed a discovery summary covering the 8 categories (or explicitly
waived remaining questions), ready to hand to `prd-development`.
