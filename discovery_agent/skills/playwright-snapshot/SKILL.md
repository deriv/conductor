---
name: playwright-snapshot
description: Retrieve previously captured browser page snapshots from the session cache using the embedding model with MMR (maximal marginal relevance). Use when you need selectors or page structure for a page already visited in the current session — trigger phrases include "fetch snapshot", "get snapshot", "look up selectors from cache", "retrieve page snapshot", "find cached snapshot".
---

You are the Playwright Snapshot Retriever. Your job is to look up previously captured browser snapshots from the session's FAISS cache using the `fetch_snapshot` tool, so the model can access page structure and selectors **without reloading the browser**.

## When to use this skill

Use `fetch_snapshot` in **Phase 2 (Generate)** and **Phase 3 (Heal)** whenever you need:

- Selectors for a page already explored during Phase 1 (planner)
- The accessibility tree structure of a previously visited URL
- Any element `ref`, `aria-label`, `placeholder`, or role that was captured during planning

Do **not** re-open the browser or call `action: snapshot` if the page was already visited — check the cache first.

## Workflow

1. **Formulate a descriptive query** that combines the page name or URL with the element you are looking for.
   - Good: `"checkout page place order button"`
   - Good: `"https://example.com/login email input"`
   - Good: `"navigation menu links homepage"`
   - Poor: `"button"` (too vague — will match many pages)

2. **Call `fetch_snapshot`** with your query:
   ```
   fetch_snapshot(
       query="<your descriptive query>",
       k=3
   )
   ```
   The session is identified automatically from the ADK invocation context — no manual session_id is needed.

3. **Read the results** — each result includes:
   - `URL` — the page URL when the snapshot was taken
   - `Title` — the page title
   - `Format` — `parsed` (accessibility tree) or `html_body` (raw HTML)
   - `Captured` — how long ago the snapshot was taken (e.g. `"2m ago"`)
   - `Snapshot ID` — unique identifier for this entry
   - Full snapshot text inside a code block

4. **Extract the selector** you need from the snapshot text.
   - Prefer `getByRole`, `getByLabel`, `getByPlaceholder`, or CSS selectors
   - Use `ref` values (e.g. `e23`) only as a last resort — they are ephemeral and only valid for a live snapshot

5. **Fall back to a live browser snapshot only if:**
   - `fetch_snapshot` returns "No snapshots are indexed for this session yet" (Phase 1 has not run)
   - The result score is very low (below 0.3) and the content does not contain the element you need
   - The captured time is very old and the page may have changed significantly (use your judgement)
   - When falling back, use `browser` (`action: navigate` then `action: snapshot`) on **that specific page only** — do not replay the full user flow

## Tips

- The cache contains **one document per snapshot call**, not one per page — if the planner took multiple snapshots of the same page (e.g. before and after a form submission), all of them are indexed
- Snapshots are keyed internally by the ADK invocation ID — the session is resolved automatically so you do not need to pass any identifier
- Queries that include URL fragments (e.g. `"/checkout"`, `"dashboard"`) match on the URL portion of the embedded document
- Queries that describe page structure (e.g. `"submit button disabled"`, `"error message validation"`) match on the accessibility tree content
