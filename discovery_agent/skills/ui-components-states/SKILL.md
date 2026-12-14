---
name: ui-components-states
description: Check buttons, forms, empty states, loading states, edge-case content, and tap targets. Use for functional-UI polish and state coverage.
---

# Component & State Checks

Reach each state (default, populated, empty, error, loading) and screenshot it, then verify:
- Destructive actions are visually distinct and, when irreversible, confirmed. Disabled states look disabled but stay legible.
- Every input has a visible label; placeholder text is never the only label. Error messages are specific, adjacent to the field, and don't rely on color alone.
- Empty states are designed: they explain the screen and offer the primary action — never a bare table header or blank area.
- Loading states exist for anything async; layout doesn't jump when content arrives (reserved space or skeletons).
- Edge content: long names, large numbers, zero counts, and missing images don't break layout. Test worst-case data, not happy-path fixtures.
- Mobile tap targets ~44x44pt minimum and not adjacent to destructive targets.

Record supported violations in `audit/raw_findings.md` using the normal mobile raw finding format. Cite `ui-components-states` in `Principle/guideline` or `Notes for triage` and reference exact screenshot evidence from `audit/evidence/`.
