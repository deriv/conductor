---
name: website-cloning
description: >
  Capture a reference site page-by-page (full rendered HTML + computed styles +
  screenshots to disk), mirror its real assets, repoint references locally, then
  score the rebuild with compare_screenshots / compare_computed_styles. Load when
  a spec asks to reproduce an existing website's pages, not just match its look.
---

# Website cloning (capture → mirror → rebuild → score)

## When to use

Load this when the spec or user asks to **reproduce pages of an existing site** — same
layout, same copy, same assets. For matching only a brand's *look* (palette, typography,
spacing) while building your own pages, use `reference-design-capture` instead: it
produces a small `design-tokens.json` and stops there, which is the right scope for a
visual-match requirement.

Never clone a site nobody asked you to clone, and never expand a "make it look like X"
request into a full mirror on your own.

## Non-goals — route discovery is not automated

There is deliberately **no crawler tool**. Enumerate routes the way `web-discovery`
requires: open the one starting URL you were given, snapshot, and follow real hrefs from
the page. Do not construct, guess, or recall URLs, and do not fetch `sitemap.xml` to
manufacture a route list. Write the routes you actually reached into the change's
`tasks.md` and work that list — a clone of 6 real pages beats a guessed list of 40.

## Output layout

Everything lands under the change folder (which is inside `/tmp/...`, so it satisfies the
`savePath` rule):

```
openspec/changes/<change>/reference-capture/
  routes.md                 # route -> captured files, written by you
  <route-slug>/
    page.html               # full rendered DOM, untruncated, hidden elements kept
    computed-styles.json     # per-element computed styles
    desktop.png / mobile.png # full-page screenshots per breakpoint
```

## Procedure

### 1. Capture each route

Per route, per breakpoint that the spec cares about:

```
browser_tool open targetUrl=<route> width=1440 height=900
browser_tool snapshot snapshotMode=html_full savePath=/tmp/<project>/openspec/changes/<change>/reference-capture/<slug>/page.html
browser_tool screenshot fullPage=true description="<route> desktop" savePath=.../<slug>/desktop.png
browser_tool act kind=evaluate savePath=.../<slug>/computed-styles.json fn=<the computed-styles snippet from website-builder>
```

`savePath` is **mandatory** on the snapshot and the evaluate, not optional tidiness:
without it both payloads are capped and you receive a truncated fragment of a real page.
With it, the file on disk is the full document with hidden elements intact — the
collapsed mobile nav, modals, and dropdown panels you would otherwise never see — and
only a summary enters your context. Read the file with `read_text_file` in sections as
you build; do not try to hold a whole page in context.

For mobile, `close` the tab and `open` again with phone `width`/`height` (see
`web-discovery`) — `navigate` does not resize.

### 2. Discover and mirror the assets

```
discover_website_assets(page_url=<route>)                      # stylesheets followed by default
download_website_assets(urls=[...], dest_dir="<app>/public/assets", preserve_path=True)
```

`discover_website_assets` follows the page's `<link rel=stylesheet>` files, so
`@font-face` sources, CSS background images, and sprite sheets are in the list — check
`stylesheets.fetched` in the result to confirm they were actually read. `preserve_path`
mirrors each asset under `<host>/<path>` so two different `logo.svg` files stay distinct.

Only use URLs the tool actually returned. Never invent an asset URL, and never substitute
a placeholder for an asset that is discoverable this way.

### 3. Repoint references at the local copies

```
rewrite_asset_references(file_paths=[".../page.html", ".../*.css"],
                         mapping=<the mapping from download_website_assets>,
                         local_url_prefix="/assets")
```

Skipping this is the most common way a "finished" clone stays broken: the markup still
points at the origin's CDN, so it renders correctly for you and breaks for anyone without
that origin reachable. Check `remaining_external_refs` in the result — anything listed is
still being fetched from the reference site. Download those and run it again, or
consciously accept them (e.g. a third-party analytics script you are not cloning).

### 4. Build, then score — do not eyeball it

Build the page from the captured HTML as the source of truth for structure and copy,
following `website-builder` for the styling stack and `spec-based-coder` for the OpenSpec
lifecycle. Then bring up the dev server (`start_background_process`), screenshot the
built page the same way, and score it:

```
compare_screenshots(baseline_path=".../<slug>/desktop.png", candidate_path="/tmp/built-<slug>.png")
compare_computed_styles(baseline=<reference computed-styles.json>, candidate=<built dump>)
```

- `compare_screenshots` gives `match_score`, a `diff_bbox`, and a `grid` — the grid cells
  tell you *where* to look.
- `compare_computed_styles` gives the actionable read: start from `mismatch_summary`. One
  wrong font shows up as `fontFamily` across dozens of elements, which is a single fix,
  not dozens of bugs. Work the summary top-down, then re-score.

State the score you reached in the change's `tasks.md`. If you stop below the target,
say so explicitly and list what still differs — a silent "done" on a 0.6 match is a
false report.

## Interaction with other skills

- `web-discovery` — owns browser behaviour and the no-hardcoded-URL rule. It governs how
  you reach each route; this skill governs what you capture once there.
- `reference-design-capture` — the values-only alternative. If it already ran for this
  change, reuse its `reference-assets/` instead of re-downloading.
- `website-builder` — the Executor/Verifier rules (tests, coverage, production build)
  still apply in full; the scoring above is *added* to them, not a substitute.
- Org design system (design system) — when the rebuild targets the org's own stack,
  component structure and accessibility still come from design system. A captured DOM is
  evidence of layout and copy, not a licence to paste foreign markup into a design system app.
