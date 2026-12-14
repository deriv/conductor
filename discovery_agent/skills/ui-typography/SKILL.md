---
name: ui-typography
description: Check line length, alignment, line height, type scale, link affordance, and casing. Use for text readability or type inconsistency issues.
---

# Typography Checks

Screenshot the screen, then verify:
- Body text line length ~45–75 characters.
- Body text left-aligned (right-aligned for RTL); centered only for short headlines.
- Line height proportional: taller for small body text, tighter for large headings.
- Font sizes come from a defined scale; near-duplicates on one screen (15px vs 16px) are violations.
- Links in body copy are distinguishable; interactive text doesn't look like plain text.
- All-caps only for short labels, with letter-spacing.

Record supported violations in `audit/raw_findings.md` using the normal mobile raw finding format. Cite `ui-typography` in `Principle/guideline` or `Notes for triage` and reference exact screenshot evidence from `audit/evidence/`.
