---
name: ui-depth-separation
description: Check border usage, shadow/elevation consistency, and separation of overlapping elements. Use for flat, line-heavy, or visually muddy screens.
---

# Depth & Separation Checks

Screenshot the screen, then verify:
- Borders are not the only separation tool; in line-heavy UIs, spacing or background-color difference should replace some borders.
- Shadows follow an elevation system: small for slightly raised elements (cards, buttons), larger for overlays (dropdowns, modals). Arbitrary mixed shadows are violations.
- Overlapping elements (badges, stacked avatars) have clean separation from what's behind them.

Record supported violations in `audit/raw_findings.md` using the normal mobile raw finding format. Cite `ui-depth-separation` in `Principle/guideline` or `Notes for triage` and reference exact screenshot evidence from `audit/evidence/`.
