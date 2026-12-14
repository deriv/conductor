---
name: product-mockup
description: Generate an interactive, self-contained product mockup (a clickable HTML prototype) from a product brief or PRD, using the design system configured for the target repository. Use in the authoring pipeline, between the PRD and the spec draft, so stakeholders review the real flow and states rather than a static wireframe.
type: workflow
inputs: a PRD or product brief - problem, users, the primary flow, and any stateful behaviours
outputs: mockup.html - one self-contained file (inline CSS/JS, no external assets)
best_for: turning approved product intent into a reviewable, clickable prototype before the spec is written
---

# Product mockup (org design system)

## When to use

After a PRD or brief exists and before the spec is drafted. Produce a clickable prototype that walks the primary flow and lets a reviewer toggle the states that matter, so the mockup can be pointed at from the spec and the demo states map to the spec's requirements.

## Output contract

- **One file**, `mockup.html`, written to the change folder (`openspec/changes/<change>/mockup.html`).
- **Self-contained**: all CSS in a single `<style>`, all JS in a single `<script>`, no external fonts, scripts, stylesheets, or images. It must render with no network access (CSP-safe) so it works both opened locally and published as an artifact.
- **Body-only**: no `<!doctype>`, `<html>`, `<head>`, or `<body>` wrapper - author the page content directly, so the same file doubles as an artifact source and opens standalone.
- **ASCII-safe**: use HTML entities (`&mdash;` `&rarr;` `&times;` `&#9633;`) instead of non-ASCII glyphs, so it renders correctly without a charset declaration.
- **Accessible**: visible `:focus-visible` states, keyboard activation (Enter/Space) for anything clickable, and `@media (prefers-reduced-motion: reduce)` disabling transitions/animations and any auto-advance.

## Org design system tokens

**Check the target repo's actual stack before choosing a base — do not assume.** Call
`fetch_design_system_guide` and, if the target repo is known, `list_design_system_components` against it.
Three stacks exist and they are **not interchangeable**:

- `@your-org/design-intelligence-layer` — shadcn/ui components + Figma-driven tokens, Tailwind v4,
  React 19. Claims pre-composed page-level **blocks** (hero sections, navbars, banners), but treat
  its block names as unverified until `list_design_system_components` actually resolves them in the target
  repo/npm.
- `@your-org/ui` (+ `@your-org/tokens`) — real, npm-public, **proven working**
  page-level blocks (`Hero`, `Navbar`, `Footer`, `Stats`, `CTABanner`, `FeatureCards`, ...) and
  app-shaped primitives (`BottomSheet`, `Tabs`, `Table`, `Pagination`, `Accordion`, `Chip`, `Tag`).
  Reference implementation: `website-design-your-org-com`.
- `@your-org/ui-tokens-components` (+ `@your-org/icons` / `@your-org/illustrations` /
  `@your-org/logos`) — Figma-synced **primitives only** (Button, Card, TextField, ...), no
  pre-built page-level blocks.

If you don't know which one the target repo installs, default to `@your-org/ui` for
page-level blocks (it's the one guaranteed to actually exist and render as designed) and
`@your-org/ui-tokens-components` for primitives — don't name an
`@your-org/design-intelligence-layer` block unless you've confirmed it resolves. Naming a mockup
block that Apply-time can't find (e.g. `HeroDesktopHomeWithBalance`) sends the coder into
`openspec/changes/<name>/design.md` with a component that doesn't exist, and it will either invent
one or fall back to bare `<div>`/`<Card>` stacks. State which stack the mockup assumes at the top
of `design.md`, and only name block-level components you've confirmed exist in that stack.

Inline this token set (works for either stack; skip if a Figma frame gives you real values):

- Ground `#14171F`; surface `#181C25`; panel `#21252F`; elevated `#2A2F3B`; hairline `rgba(255,255,255,.08)`.
- Brand accent `#597065` — spend it only on the primary action and active toggles; pressed `#3d5247`.
- Text `#FFFFFF` / `#9AA4B2` / `#6B7480`.
- Semantic `success #2FC17A`, `held/warning #F5A623` — kept distinct from the brand accent.
- Radii 22 / 14 / 10; pill-shaped buttons; a platform system font stack; `tabular-nums` for counts.

Mirror these design system components: Button (primary / secondary / ghost), TextField, Card, List/ListItem, Toast/Notification, Banner, Dialog, Result/EmptyState, and a segmented control for the toggles.

**When a Figma link/frame is available**, pull real layout/spacing/type from it via
`figma_get_design_context` / `figma_get_screenshot` before laying out the mockup — the token
values above are a fallback, not a substitute for the real design.

When a Figma frame URL is supplied, also create a binding `visual-acceptance.yaml`
in the change root. Use leaf screen/frame nodes, not a flowchart/canvas/section node:

```yaml
version: 1
figma_required: true
thresholds: { screenshot: 0.95, dom: 0.95, styles: 0.95 }
targets:
  - id: login-main-desktop
    route: /login
    state: main
    fixture: auth.login-main
    baseline: openspec/changes/CHANGE/reference-screenshots/login-main-desktop.png
    baseline_sha256: REPLACE_WITH_64_CHARACTER_SHA256
    viewport: { width: 1280, height: 800 }
    figma: { file_key: FILE_KEY, node_id: "12:34", node_type: FRAME }
    allowed_differences: []
```

The baseline must be the committed, viewport-sized render of that exact Figma
node. `validate_visual_acceptance_contract` verifies its SHA-256, dimensions,
actual Figma node type, and pixels against a fresh Figma REST render.
Use `export_figma_baseline` to write the binary PNG into the cloned repository;
copy the returned digest, viewport, and normalized Figma fields into the contract.
Do not stage acceptance baselines through a separate `/tmp` download: the exporter
writes into the same bound executor workspace that the validator reads.

Add one target per route/state/breakpoint. Thresholds may be raised but never
lowered below deployment settings. Call `validate_visual_acceptance_contract`
before the spec PR is opened. A change with no Figma URL needs no
`visual-acceptance.yaml`.

**When a `design-tokens.json` exists** in the change folder (produced by
`reference-design-capture` for a named reference site), use its captured colors/typography/
spacing instead of the inline token set above — same precedence rule as Figma: the inline
tokens above are a fallback for when neither a Figma frame nor a captured reference exists,
not a default to prefer over real values.

## Structure (the pattern)

- A **phone frame** (390 wide: status bar -> scrollable screen -> home indicator) beside a **control panel**.
- The control panel has **Variations** (layout choices the PRD leaves open) and **Demo state** (the PRD's stateful behaviours) plus any `Simulate ...` buttons and a `Reset`. Every demo state must correspond to a spec requirement (e.g. verified -> the main action is available; not-verified -> held).
- **Screens** are derived from the PRD's primary flow (entry -> action -> review -> result), plus overlays (toast, banners). For a scan/QR flow, include a **capture screen** (a camera viewfinder that resolves into the next screen) rather than jumping straight through.
- A small **state machine** in JS: a single state object and a `render()`; event-delegated `[data-action]` clicks; preserve typed field values across screens; guard any timers so navigating away cancels them.

## Steps

1. **Read the PRD.** Extract the primary flow (the screens), the stateful behaviours (which become demo-state toggles), and any open layout variations.
2. **Map states to requirements.** For each demo-state toggle, name the spec requirement it demonstrates - this is what keeps the mockup and spec honest.
3. **Generate `mockup.html`** following the output contract, tokens, and structure above.
4. **Self-check.** `node --check` the extracted script; confirm no external requests, focus states present, entities used, reduced-motion handled; click the flow through end to end (including any capture screen).

## Reference implementation

The Your Org Pay send + share-QR + scan-to-pay prototype, built to this skill — in `org-skills` at
`spec-tasks-to-issues/examples/openspec/changes/your-org-pay-send/mockup.html`. Match its quality and
conventions.

## Definition of done

- One self-contained `mockup.html` in the change folder; the primary flow clicks through; each demo state maps to a spec requirement; it passes the self-check; and it both publishes as an artifact and opens locally.
