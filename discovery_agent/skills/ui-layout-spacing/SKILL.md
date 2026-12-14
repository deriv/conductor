---
name: ui-layout-spacing
description: Check white space, spacing-as-grouping, alignment, and max widths on a screen. Use for cramped, misaligned, or stretched layouts.
---

# Layout & Spacing Checks

Screenshot the screen, then verify:
- White space is deliberate; cramped clusters of unrelated elements are violations.
- Space within a group is smaller than space between groups; a label sits closer to its own field than to the previous field.
- Elements are not stretched to fill width by default; forms and reading columns have a sensible max width.
- Alignment is consistent per column; numbers in tables are right-aligned.
- Spacing values look like they come from a fixed scale, not arbitrary per-screen numbers.

Record supported violations in `audit/raw_findings.md` using the normal mobile raw finding format. Cite `ui-layout-spacing` in `Principle/guideline` or `Notes for triage` and reference exact screenshot evidence from `audit/evidence/`.
