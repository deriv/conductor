---
name: reference-design-capture
description: >
  Crawl a named reference site with browser_tool and extract a minimal
  design-tokens.json (palette/typography/spacing/screenshots) into the
  OpenSpec change folder. Load during spec_agent's Explore/Propose, only
  when a spec/user names a reference site whose visual look must be matched.
---

# Reference design capture

## When to use

Only when the spec or user explicitly names a reference site or brand whose visual look
(colors, typography, spacing, or layout) must be matched — e.g. "make this look like
your-app.com" or a named competitor. Skip entirely otherwise; never fabricate a reference
or run this against a site nobody asked to match.

If the spec asks to **reproduce the site's pages** (same layout, copy, and assets) rather
than match its look, this skill is the wrong scope — load `website-cloning` instead.

## Output

- `openspec/changes/<change>/design-tokens.json`
- `openspec/changes/<change>/reference-screenshots/*.png`
- `openspec/changes/<change>/reference-assets/*` — real asset files (logos, hero
  images, icons, fonts) worth reusing, saved via `download_website_assets` (see
  step 5 below). Optional — only when the spec/mockup actually needs a real asset
  from the reference site, not a full mirror of every image on it.

This is primarily a **values** artifact, not a layout/component spec — design system still owns
component structure, behavior, and accessibility. The `design-tokens.json`/screenshots
only feed CSS-variable overrides; `reference-assets/*` are real files the Coder can drop
straight into the app.

## Procedure (reuses `browser_tool` only — no new tooling)

1. `navigate`/`open` each key page/breakpoint that matters to the spec (e.g. homepage
   desktop + mobile).
2. `screenshot` (`fullPage: true`, `savePath` under the change folder's
   `reference-screenshots/` directory).
3. `evaluate` the same JS pattern `website-builder` uses for its `live_computed_styles`
   Figma-diff snapshot — walk `document.querySelectorAll('body *')` and collect
   `fontFamily`/`fontSize`/`fontWeight`/`lineHeight`/`color`/`backgroundColor`/
   `borderRadius`/`boxShadow` plus box geometry per visible element — pointed at the
   reference site instead of a built app. Pass `savePath` on the `evaluate` (e.g.
   `/tmp/<project>/openspec/changes/<change>/reference-computed-styles.json`): a real
   page's dump is far past the inline payload cap, so without it you distil tokens from
   a truncated fragment. Keeping the file also lets the Coder's Verifier run
   `compare_computed_styles` against it later.
4. **Distill, don't dump.** Reduce the raw per-element array to the minimal schema below:
   most-frequent background/text/accent/semantic colors by role, heading/body font
   family+size+weight, and a base spacing unit + radius scale. The raw per-element JSON
   is scratch work for this step only — never commit it as the artifact.
5. Write `design-tokens.json` to the change folder. Record screenshot paths **relative to
   the change folder** so they still resolve after a fresh clone into a different `/tmp`
   project path later.
6. If the spec/mockup calls out a specific real asset from the reference site (its logo,
   a hero image, a brand icon) — not just its color/typography values — call
   `discover_website_assets(url)` on the relevant page to find the actual asset URL, then
   `download_website_assets(urls, dest_dir="<project_path>/openspec/changes/<change>/reference-assets")`
   to save it. In remote agent sessions the downloader writes directly through the
   bound code-executor workspace; do not stage assets in a separate `/tmp` directory.
   Skip this step entirely when nothing in the spec needs a real file; don't
   mirror every image on the reference site by default. Linked stylesheets are followed
   by default, so a brand **font** file shows up here (type `font`) even though it is
   declared in external CSS and appears nowhere in the HTML — capture it when the
   typography token names a non-system family, or the rebuild silently falls back.

## Schema (fixed, minimal)

```json
{
  "source": { "url": "https://your-app.com", "capturedAt": "<ISO timestamp>" },
  "colors": {
    "background": "#14171F",
    "surface": "#181C25",
    "text": "#FFFFFF",
    "textMuted": "#9AA4B2",
    "accent": "#597065",
    "success": "#2FC17A",
    "warning": "#F5A623"
  },
  "typography": {
    "fontFamily": "Inter, sans-serif",
    "headingSize": "48px",
    "headingWeight": "700",
    "bodySize": "16px",
    "bodyWeight": "400"
  },
  "spacing": {
    "baseUnit": "8px",
    "sectionGap": "96px",
    "radius": "14px"
  },
  "screenshots": [
    "reference-screenshots/home-desktop.png",
    "reference-screenshots/home-mobile.png"
  ]
}
```

## Downstream consumers

- `spec-authoring` surfaces these captured values into the change's own `spec.md` (as the
  evidence behind a visual-match requirement's scenario) and `design.md` (as input to its
  styling-approach choice) — this artifact feeds the spec itself, not just the coder.
- `product-mockup` uses captured values instead of its inline fallback token set.
- The coder applies captured values by overriding design system's own
  CSS variables when the design system is the chosen styling approach (never by stripping the design system or
  forking its CSS); when `design.md` instead chooses Tailwind or custom CSS, the coder
  applies these values directly as Tailwind theme values or CSS custom properties.
- `spec_coder_agent`'s Verifier diffs the rendered app against `screenshots` the same way
  it diffs against a Figma frame.
- `spec_coder_agent` copies files from `reference-assets/` (when present) straight into
  the app's own asset directory instead of leaving a real-asset slot empty — see
  `website-builder`'s "Real assets from a reference site" section.
