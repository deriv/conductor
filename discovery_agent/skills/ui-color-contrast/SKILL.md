---
name: ui-color-contrast
description: Check text contrast, color-as-only-signal, accent discipline, semantic color consistency, and dark mode. Use for legibility or color-system issues.
---

# Color & Contrast Checks

Screenshot the screen (light and dark mode if available), then verify:
- Normal text ~4.5:1 contrast, large text ~3:1. Grey text on colored backgrounds must be a tint of the background, not flat grey or reduced opacity.
- Color is never the only signal — states (error, success, selected) also differ by icon, weight, or text.
- One accent color dominates; many saturated colors with no system is a violation.
- Semantic colors consistent app-wide (same red for destructive, same green for success).
- Dark mode: pure-black backgrounds with pure-white body text, or light-mode shadows carried over, are violations.

Record supported violations in `audit/raw_findings.md` using the normal mobile raw finding format. Cite `ui-color-contrast` in `Principle/guideline` or `Notes for triage` and reference exact screenshot evidence from `audit/evidence/`.
