---
name: ui-visual-hierarchy
description: Check that each screen has one dominant primary action and clear visual emphasis (weight/color before size, data louder than labels). Use for hierarchy or emphasis problems.
---

# Visual Hierarchy Checks

Screenshot the screen, then verify:
- One clear primary action per screen, visually dominant (solid, high-contrast). Secondary = outline/lower contrast; tertiary or rare-destructive = link-styled.
- Emphasis uses font weight and color before font size; supporting text is de-emphasized by softer color or lighter weight, not only smaller size.
- Labels are not louder than data — prefer value-led formats ("12 left in stock" over "Stock: 12").
- Icons are not visually heavier than the text they support.

Record supported violations in `audit/raw_findings.md` using the normal mobile raw finding format. Cite `ui-visual-hierarchy` in `Principle/guideline` or `Notes for triage` and reference exact screenshot evidence from `audit/evidence/`.
