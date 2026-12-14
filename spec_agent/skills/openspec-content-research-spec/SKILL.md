---
name: openspec-content-research-spec
description: >-
  Evidence-based methodology for specifying an existing live product surface
  (website, portal, content estate) exhaustively, page by page, when a change
  reconciles or rebuilds that surface against its live version. Use during
  Propose Flow (step 5, artifact generation) whenever the page/document
  catalogue is too large or too content-heavy for a single capability spec to
  hold. Produces a content-spec bundle (sitemap, page-level specs, shared
  registers) as a sibling artifact referenced by design.md/tasks.md — never
  inlined into specs/<capability>/spec.md.
---

# Specify an Existing Live Surface, Page by Page

## When to use

- The change reconciles, audits, or rebuilds an existing live website,
  portal, or content estate against its current state.
- The page/document catalogue is large enough (dozens to hundreds of items)
  that it cannot be captured as prose bullets inside one capability spec.

Do not use this for a green-field feature with no live surface to capture —
that is the ordinary `openspec-propose` path with a normal capability spec.

## Why a capability spec alone is not enough

OpenSpec's `specs/<capability>/spec.md` schema (`ADDED Requirements` +
`#### Scenario`, `SHALL` statements) specifies **behavior**, not verbatim
content. Do not stretch it to hold page-by-page copy, screenshots, or a legal
corpus — that bloats every future spec review and still won't be exhaustive.
Instead, cite the content-spec bundle from it: *"Page X SHALL be built from
`content-spec/03_pages/<section>/<page>.md`."*

## Evidence rules (non-negotiable)

1. **Never invent.** Every fact, figure, URL, or line of copy must trace to
   an actual capture (browser tool navigation + snapshot) or a file/URL the
   user supplied. If it cannot be traced, it does not go in the doc.
2. **Cite every figure.** Marketing figures/claims carry
   `(source: URL, captured YYYY-MM-DD)`.
3. **Legal text is verbatim.** Copy regulatory/legal content
   character-for-character — no paraphrasing, no "improvements."
4. **Unknowns are marked, not filled.** Write exactly
   `Not documented — requires <role> input` and log it in that page's edge
   cases / open-items section.
5. **Capture before writing.** Use the browser tool
   (`open`/`navigate`/`snapshot`) to actually visit a page before writing its
   spec file. A page spec written without a capture violates rule 1.

## Bundle layout

Write everything under `<changeRoot>/content-spec/`, alongside the standard
OpenSpec artifacts (never inside `specs/<capability>/`):

- `00_overview.md` — the sitemap: one row per page/document with its URL,
  its spec file path, and a status (`existing` / `new` / `template-instance`
  / `external` / `retired`).
- Root-level **register** files for anything meant to be a single source of
  truth reused by every page — voice & tone rules, a figures register, the
  tracking-event taxonomy. Page specs reference these by name; they do not
  restate the rules.
- `03_pages/<section>/<page>.md` — one file per existing page, grouped by
  section (mirrors the site's own IA).
- `04_new_pages/*.md` — one file per new page introduced by the change.
- `05_legal/**` — verbatim legal corpus, only if the change touches legal
  copy.
- `_manifest.md` — the resumable checklist described below.

`design.md` and `tasks.md` reference this directory and its manifest; they
do not duplicate its content.

## Page-spec template

Each page file follows this shape (adapt section names to the domain, keep
the order):

1. Purpose & target audience
2. Content inventory — every section, verbatim, in page order; every
   figure/claim cited per evidence rule 2
3. Product reality / handoff notes — logged-in variance, off-estate links,
   auth boundaries
4. Components & layout — desktop/mobile
5. SEO — title, meta description, canonical, hreflang, schema
6. Tracking — one row per UI element → event → parameters
7. Assets — image/icon slots with alt text
8. Localisation
9. Edge cases
10. Contradictions / open items log

## The manifest: handling catalogues too large for one pass

1. Build the full page list first (from the sitemap or the user-supplied
   inventory) and write it to `_manifest.md` as a checklist — one line per
   page, `[ ]` / `[x]`.
2. Mirror it into `TodoWrite` so progress is visible within the session.
3. Work through the checklist in section order, one page at a time:
   navigate → snapshot → write the file → check the manifest line → advance.
4. Large catalogues (dozens to hundreds of pages) are expected to span
   multiple turns or sessions. Never silently collapse the remaining items
   into a single "pending" prose line in `tasks.md` — the manifest is the
   resumable source of truth for what's left; the next session picks up from
   the first unchecked line.
5. If the session ends before the manifest is complete, report exact
   progress (`X of N pages complete`) instead of declaring the artifact done.

## Guardrails

- Never write one page's content into another page's spec file.
- Never fabricate a page's content because the live page is unreachable —
  mark it `Not documented — requires <role> input` (evidence rule 4) and
  keep going.
- The capability spec stays behavioral: it references `content-spec/` by
  path, it never restates its content.
- Registers (voice, figures, tracking) are single-source-of-truth files —
  page specs cite them, they do not copy the rules inline.
