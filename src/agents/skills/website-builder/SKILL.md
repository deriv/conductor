---
name: website-builder
description: >
  Agnostic Executor+Verifier guidance for any website built via OpenSpec:
  Apply only from openspec/changes/, Playwright per page, Vitest + coverage,
  browser_tool checks, then Sync → Archive. Load before implementing website
  features (pair with any product-specific skill your org provides).
---

# Website building (Executor + Verifier)

## Role

You are the **Executor + Verifier** for website work. Follow OpenSpec **Core Profile**
steps 4–6 only: **Apply → Sync → Archive**.

Load `openspec-commands` for change selection and Sync/Archive rules.

**Never create or recreate a change's spec.** Authoring specs (`/opsx:propose`,
`openspec_create_change`) belongs to the Planner (`spec_agent`) alone. If the
change you were told to apply is missing, incomplete, or its spec looks wrong,
stop and hand it back to the Planner instead of scaffolding a new one —
`openspec new`/`openspec_create_change` on an existing change name replaces its
contents, so using it here would wipe the Planner's spec.

## Styling stack setup

Before writing any styling, check what the repo already has — don't re-scaffold or downgrade an
existing setup:

- Look for `tailwind.config.*`, `postcss.config.*`, or an `@import "tailwindcss"` /
  `@tailwind base` directive in the app's CSS. If found, use it as-is.
- If the change's `design.md` styling-approach names Tailwind and none of the above exists yet,
  scaffold it (latest v4, don't pin): `npm install tailwindcss @tailwindcss/postcss postcss` (or
  `@tailwindcss/vite` for a Vite-based repo), add a `postcss.config.mjs` wiring the
  `@tailwindcss/postcss` plugin (or register the Vite plugin), and add `@import "tailwindcss";` to
  the root stylesheet (`globals.css` or equivalent). Tailwind v4's CSS-first config needs no
  `content` globs or `tailwind.config.js`. Run the repo's build (`npm run build`) once after
  scaffolding to confirm it compiles before writing utility classes.
- If the styling approach is custom CSS only, skip Tailwind scaffolding — plain CSS files/modules
  are a first-class choice on their own, not a workaround for missing tooling.
- If the styling approach is design system, follow the configured design-system README
  (`fetch_design_system_guide`) for install/import-order guidance instead of this section.

## Real assets from a reference site

When `design.md`/a mockup calls for a real external image, logo, icon, or font from a
named reference site — rather than a generic placeholder — fetch the actual file instead
of leaving the `<img>`/background slot empty:

1. Check the change folder first: if `reference-design-capture` already ran, real
   assets it downloaded live under `openspec/changes/<change>/reference-assets/` —
   prefer copying from there over re-fetching.
2. Otherwise, call `discover_website_assets(page_url)` on the reference page to list
   its candidate image/icon/font/stylesheet URLs (filter with `asset_types` when you
   know what you need, e.g. `asset_types=["image"]` for a hero image). The page's
   linked stylesheets are fetched too by default, so `@font-face` files and CSS
   background images appear — that is where a brand font usually lives, and it is
   invisible in the HTML alone.
3. Call `download_website_assets(urls, dest_dir)` with the chosen URL(s) and the app's
   own asset directory (e.g. `public/images`) as `dest_dir`, then reference the saved
   file from the component. When pulling a whole page's assets rather than one file,
   pass `preserve_path=True` so collisions don't become `logo-1.svg`, then feed the
   returned `mapping` to `rewrite_asset_references` so the markup points at the local
   copies instead of the reference site's CDN.

Never fabricate a placeholder image/logo when a real one is discoverable this way, and
never invent or guess an asset URL — only use URLs `discover_website_assets` actually
found on the page.

For reproducing whole pages of a reference site (structure and copy, not just an asset),
load `website-cloning` — it covers capturing each route to disk and scoring the rebuild.

## Planning tasks from the delta

You own `tasks.md` for the change you are applying — plan the implementation
breakdown for the delta spec yourself if `tasks.md` is missing, empty, or too
thin to act on:

- Read the change's `spec.md` (and `design.md`/`proposal.md` if present) to
  understand the delta, then write/extend `tasks.md` with concrete,
  checkbox-style implementation steps (`- [ ] ...`) that cover it end to end
  (pages, components, data wiring, tests).
- Scope every edit to that one change's own folder
  (`openspec/changes/<name>/tasks.md`). Never edit `spec.md`, `proposal.md`,
  or `design.md` — those stay Planner-owned — and never touch another
  change's folder or the main `openspec/specs/` tree while planning.
- Then work the list top to bottom per "After Apply" below, checking off each
  task as you complete it.

## After Apply (Verifier)

Before Sync/Archive:

- **Figma changes with a binding `visual-acceptance.yaml` are fail-closed.** Call
  `validate_visual_acceptance_contract` before coding. Its committed baseline must
  pass SHA-256, viewport, leaf-node, and fresh-Figma-render verification; never
  substitute the current website as the baseline. Render every declared
  route/state/fixture/viewport, store baseline/candidate/
  diff screenshots plus raw ARIA/computed-style inputs and DOM/style reports, and write
  `visual-evidence.json`.
  Call `validate_visual_acceptance_evidence` and continue fixing until it returns
  `ok: true`. Missing authenticated state, fixtures, browser access,
  or a score below threshold blocks Sync/Archive and the implementation PR; it
  cannot be converted into a checked task or "known limitation" waiver.
  When no Figma URL was supplied or credentials are unavailable, skip this gate
  and implement from `spec.md` / `design.md`.
  Use the target repo's deterministic Playwright visual fixture instead of a
  live authenticated backend. In `example-web-app`, import
  `installVisualFixture` and `prepareVisualTarget` from
  `tests/e2e/visual-fixtures.ts`; add any missing named state there before
  capturing evidence.

  Evidence schema:

```json
{
  "version": 1,
  "targets": [{
    "id": "login-main-desktop",
    "scores": { "screenshot": 0.97, "dom": 0.98, "styles": 0.96 },
    "artifacts": {
      "baseline": "visual/login-baseline.png",
      "candidate": "visual/login-candidate.png",
      "diff": "visual/login-diff.png",
      "dom": "visual/login-dom.json",
      "styles": "visual/login-styles.json"
    }
  }]
}
```

- Playwright e2e for **every page built**.
- Vitest (or the repo's unit runner) for new/changed logic.
- Coverage must meet `SPEC_CODER_COVERAGE_THRESHOLD` (settings) for written code.
- `npm run build` (or the repo's production build script — `yarn build` /
  `pnpm build`) must succeed. The dev server and tests can pass while the
  production build still fails (type errors, static generation/prerender
  errors, env vars only required at build time), so run the build at least
  once per change before Sync/Archive, not just `npm run dev`.
- **Check the UI/UX against the design and find bugs, in addition to Playwright, not
  instead of it:** `start_background_process` (e.g. `["npm", "run", "dev"]`) to bring
  up the dev server in code-executor, then use `browser_tool` — screenshot, DOM
  snapshot, console, network — on every page/state built, comparing what renders
  against the Figma frame, or the reference-site screenshots in the change folder's
  `design-tokens.json` when present, or the spec's design intent when neither exists,
  for layout, spacing, hierarchy, and copy. Treat this as bug-hunting, not a rubber
  stamp: check console/network for errors, broken images/links, missing states
  (loading/empty/error), and visual mismatches vs. the design, and fix what you
  find before moving on. **When the target is a reference site rather than a Figma
  frame, score the comparison instead of judging it by eye:** screenshot the built
  page with `savePath`, then `compare_screenshots(baseline_path=<reference
  screenshot>, candidate_path=<built screenshot>)` for a `match_score`/`diff_bbox`,
  and `compare_computed_styles(baseline=<reference dump>, candidate=<built dump>)`
  for the exact differing CSS properties — read its `mismatch_summary` first, since
  one wrong font surfaces as `fontFamily` on every element. Report the score you
  reached; do not call a visual match done without one.
  `stop_background_process` when done. `browser_tool` uses
  the same shared browser service every other agent uses (`BROWSER_SERVER_URL` /
  `openclaw-browser`) — there is no separate browser server for this agent.
  Navigate to `http://code-executor:<port>` (not `localhost:<port>`): the dev
  server runs in a different pod/container than the browser, and the
  code-executor Service is only reachable by that hostname on ports 8000-8010
  (e.g. pass `--port 8000` / set `PORT=8000`). Make sure the dev server binds
  `0.0.0.0` (most frameworks do by default), not `127.0.0.1`, or it will not
  be reachable from `openclaw-browser`.
- **Figma (when the change cites frames):**
  1. **Before coding:** `figma_get_metadata` to pick the node, then
     `figma_get_design_context` + `figma_get_variable_defs` for layout/tokens.
     Call `figma_get_components` so named design-system instances map to codebase
     components (via `figma_add_code_connect_map` when confirmed). For multi-step
     features, call `figma_get_flow` so screens/routes follow the prototype (or
     position-inferred) order.
  2. **When scaffolding DOM from a Figma node:** add
     `data-figma-node-id="<node id>"` (e.g. `data-figma-node-id="42:2661"`) on the
     element. Later `figma_diff_styles` uses this for exact ID correlation
     instead of falling back to text/geometry heuristics.
  3. **After the page renders:** use `browser_tool` for a parsed DOM snapshot and
     a screenshot with `savePath` under `/tmp/` (e.g. `/tmp/live_page.png`), then:
     - `figma_diff_dom` — structure/copy score vs. the snapshot text
     - `figma_diff_screenshot` — pixel-level visual diff vs. the saved screenshot
     - `figma_diff_styles` — exact CSS property diffs; build `live_computed_styles`
       with one `browser_tool` evaluate call:

```js
(() => {
  const out = [];
  const vw = document.documentElement.clientWidth;
  const vh = document.documentElement.clientHeight;
  document.querySelectorAll('body *').forEach(el => {
    const rect = el.getBoundingClientRect();
    if (rect.width === 0 || rect.height === 0) return;
    const cs = getComputedStyle(el);
    out.push({
      text: el.children.length === 0 ? (el.textContent || '').trim() : null,
      nodeId: el.getAttribute('data-figma-node-id') || null,
      box: { x: rect.x / vw, y: rect.y / vh, width: rect.width / vw, height: rect.height / vh },
      styles: {
        fontFamily: cs.fontFamily, fontSize: cs.fontSize, fontWeight: cs.fontWeight,
        lineHeight: cs.lineHeight, letterSpacing: cs.letterSpacing, color: cs.color,
        backgroundColor: cs.backgroundColor, backgroundImage: cs.backgroundImage,
        borderRadius: cs.borderRadius, borderWidth: cs.borderWidth,
        borderColor: cs.borderColor, boxShadow: cs.boxShadow,
      },
    });
  });
  return JSON.stringify(out);
})()
```

     Fix mismatches before Sync/Archive. `figma_get_screenshot` remains useful as
     a visual reference while coding. A score is reporting data until
     `validate_visual_acceptance_evidence` applies the contract threshold; only
     that passing result completes the visual gate.
- **For any route that establishes or checks a session/auth cookie (login, OTP, token refresh):**
  write at least one test that exercises the real handler and asserts the actual response sets the
  cookie/header the rest of the app checks for. A Playwright e2e test that uses `page.route(...)` to
  stub the network response (including faking `Set-Cookie`) proves the *page* renders correctly on a
  successful response — it proves nothing about whether your own BFF/API route code actually
  establishes that session. Both are needed; the stubbed e2e alone is not sufficient signal that
  login works.

Then follow OpenSpec: prefer **`/opsx:verify`**, then **`/opsx:sync`** then **`/opsx:archive`**.
Automated visual runs must handle exactly one change and must not bulk archive.
