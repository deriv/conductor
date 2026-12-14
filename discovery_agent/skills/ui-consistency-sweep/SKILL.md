---
name: ui-consistency-sweep
description: Cross-screen comparison of styling, terminology, spacing tokens, and navigation patterns across a flow. Run last, after per-screen audits.
---

# Cross-Screen Consistency Sweep

Using the screenshots collected across the flow, verify:
- Same action, same styling everywhere (e.g. "Continue" identical across steps).
- Terminology consistent (not "Sign in" on one screen, "Log in" on another).
- Spacing, radius, and shadow values consistent for the same component type.
- Navigation patterns (back behavior, header layout) consistent across the flow.

Record supported violations in `audit/raw_findings.md` using the normal mobile raw finding format. Cite `ui-consistency-sweep` in `Principle/guideline` or `Notes for triage` and reference exact screenshot evidence from `audit/evidence/`.
If 3+ violations share a root cause (no spacing scale, no semantic color tokens), add a "Systemic issues" section — those are the highest-value fixes.
