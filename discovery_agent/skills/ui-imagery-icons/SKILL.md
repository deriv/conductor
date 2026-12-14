---
name: ui-imagery-icons
description: Check image treatment consistency, text-over-image contrast, icon family/size consistency, and user-generated image constraints.
---

# Imagery & Icon Checks

Screenshot the screen, then verify:
- Photos/illustrations have consistent treatment (crop ratio, overlay, tone) within a screen.
- Text over images has a contrast guarantee (overlay, gradient, or shadow).
- Icons come from one family and one optical size; upscaled small icons (blurry) or downscaled complex icons (mushy) are violations.
- User-generated images are constrained (fixed containers, background fill) so odd aspect ratios can't break layout.

Record supported violations in `audit/raw_findings.md` using the normal mobile raw finding format. Cite `ui-imagery-icons` in `Principle/guideline` or `Notes for triage` and reference exact screenshot evidence from `audit/evidence/`.
