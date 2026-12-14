---
name: web-discovery
description: >-
  How to behave when exploring or testing a web app via local `browser` /
  `browser_tool`. Load BEFORE the first browser action. For phone/mobile/layout
  tasks, ALWAYS pass width+height (CSS viewport) on open/start — never explore
  at default desktop size. Not for TestMu cloud Automate / App Automate /
  SmartUI device labs — use `testmu-testing` for those. Triggers:
  website, URL, browser_tool, local page exploration.
---

# Web Discovery — Browser Behavior

This skill governs local `browser` / `browser_tool` use. If the user wants **TestMu Automate**
(cloud browsers/devices), load `testmu-testing` instead. If exploring a **native mobile app**
on a real device, load `mobile-discovery` — do not apply rules below to native mobile (no DOM, no
`evaluate`, no `snapshot` on native mobile).

**Skill gate (visual / UX / hunt):** Before the first audited screen of a UI/UX, usability,
accessibility, visual, design, explore, discovery, journey, or bug-hunt task, load
`ui-standards-audit` (and focused `ui-*` sub-skills as needed). For native apps use
`mobile-discovery` plus `mobile-usability-audit` instead of this skill.

## HARD RULE — mobile / phone / layout exploration uses CSS viewport

When the task names a **phone**, **mobile**, **responsive layout**, or a **device** (e.g. iPhone
15 Pro Max, Galaxy S24), the **first** `browser_tool` `open` (or `start`) **MUST** include both
`width` and `height` (CSS px). Exploring at the default desktop viewport is **forbidden** for
these tasks — mobile nav, hamburger menus, and `@media` breakpoints will not appear.

| Requested device | Required `open` / `start` args |
|------------------|--------------------------------|
| iPhone 15 Pro Max / iPhone 17 Pro Max | `width=430` `height=932` |
| iPhone 15 / 15 Pro | `width=393` `height=852` |
| Samsung Galaxy S24 | `width=360` `height=780` |
| Phone named but not in table | Use closest row; ask user if unsure |

**Correct:**
```
browser_tool open targetUrl=https://your-app.com width=430 height=932
browser_tool snapshot
```

**Wrong:** `open` with only `url` / `targetUrl` (desktop default) then exploring “mobile” pages.

`navigate` does **not** set viewport — set it on `open`/`start` before exploring. If you already
opened without `width`+`height`, `close` the tab / `stop` the profile and `open` again with both.

Desktop-only tasks (no phone/mobile/layout in scope): omit `width`/`height`.

## HARD RULE — never hardcode URLs (starting page only)

The **only** application URL you may pass to `open` / `navigate` is the **starting page**
(user-provided URL or configured `DISCOVERY_*_BASE_URL`). After that first load:

1. Take a snapshot and collect real hyperlinks / nav controls on the page.
2. Reach every further surface by **clicking** those links (`act kind=click` on snapshot refs).
3. Do **not** invent or hardcode paths (`/login`, `/checkout`, `/settings`, …) and do **not** paste
   remembered deep links from prior sessions or training data into `navigate`.
4. If `navigate` is unavoidable, `targetUrl` MUST be an `href` you just read from the page —
   never a guessed or reconstructed URL.

**Wrong:** `navigate targetUrl=https://your-app.com/checkout/pay` after opening the home page
without following a real link to get there.

**Correct:** `open` the starting page → snapshot → click the Checkout / Pay link ref →
snapshot the destination.

## Core Capabilities

- Browser lifecycle: start, stop, status, profiles (openclaw, chrome)
- Tab management: open, close, focus, list
- Page interaction: navigate, snapshot, screenshot; interact via `act` (click, type, scroll, select), upload, dialog
- Advanced: PDF generation, console messages, Chrome Extension Relay, disposable email (Mailisk) for OTP/verification flows

## Browser Tool Actions

**Browser Management:** `status`, `start`, `stop`, `profiles`
**Tab Management:** `tabs`, `open` (requires `targetUrl` — alias `url` accepted), `focus` (requires `targetId`), `close`
**Page Interaction:** `snapshot` (with `snapshotMode`; optional `savePath` — see "Capturing a page to disk"), `screenshot` (requires `description`; optional: `savePath` — absolute path under `/tmp/` where the file is also saved, e.g. `/tmp/checkout.png`), `navigate` (requires `targetUrl` — alias `url` accepted), `console`, `pdf`
**Automation:** `act` (click, type, scroll, select, evaluate, close, back, forward, reload), `upload` (requires `paths`), `dialog`

**Shorthand:** Prefer `action=act kind=click …`. Top-level `action=click|type|scroll|select|…` is accepted and rewritten to `act`. Prefer `targetUrl=`; aliases `url=` / `startUrl=` are accepted for open/navigate.

**Do not pass:** freeform `instruction`/`prompt`/`value` on `act` (unsupported). **`ref` must be a snapshot token** like `e12` — never role/name text such as `button "Orders" [collapsed]`. CSS/Playwright selectors belong in `element=` (a CSS-like `ref` is remapped to `element` automatically).


**Browser Profiles:**
- **Named session profiles** (e.g. `profile="admin"`, `profile="user"`, `profile="member"`): Each unique name creates a fully isolated `BrowserContext` with its own cookies, localStorage, and session. Use these to keep multiple accounts active simultaneously — see Named Profiles below.
- **`openclaw`** (default, equivalent to omitting `profile`): Managed browser instance under the `"default"` context.
- **`chrome`**: Chrome Extension Relay — user must install OpenClaw Browser Relay extension and click the icon on the desired tab (badge shows "ON"). Use `profile="chrome"` in all actions.

## Action Types (for `act` command)

**Available native actions (always try these first, in order):**

- **`click`**: Use `ref` (snapshot reference) when available; use `element` (CSS selector) for elements without refs (e.g. calendar day cells). Flutter CanvasKit controls exposed through `flt-semantics` are automatically clicked at their semantic bounds using a real canvas pointer event; do not use `force: true` or JavaScript `element.click()`. If a visible canvas target has no usable semantic node, take a fresh screenshot, visually confirm its location, then use `kind=click x=<viewport CSS px> y=<viewport CSS px>` — never estimate from an old screenshot or use coordinates for an unobserved target. **If the response includes `newTab` (`{targetId, url, title}`)**, the click opened a hyperlink with `target="_blank"` (or `window.open()`) in a new tab — this is NOT a no-op even though the current tab's URL/DOM is unchanged. Continue on the new tab with `action=focus targetId=<newTab.targetId>` (or pass `targetId` on the next `snapshot`/`act`) before judging whether the link worked.
- **`type`**: Type text into input (requires `text`, optional `ref`).
- **`scroll`**: Scroll page (`direction`, `amount`).
- **`select`**: Select dropdown option (`ref`, `value`). For searchable dropdowns: type the search term first, take a fresh snapshot, then click the visible option by ref.
- **`close`**, **`back`**, **`forward`**, **`reload`**: Navigation actions.

**Mandatory interaction protocol — follow this exact sequence every time, no exceptions:**

1. Take a snapshot to get current element refs.
2. Attempt the native action using the element's `ref` from the snapshot (`click`, `type`, `select`, `scroll`).
3. If the element has no `ref`, attempt the native action using an `element` CSS selector instead.
4. If the native action fails, take a fresh snapshot (refs may have changed) and retry once with the updated ref.
5. **`evaluate` is step 5 only — you MUST complete steps 1–4 first.** Before writing any `evaluate` call, you must write out loud in your response:
   - Step 1 result: what the snapshot showed
   - Step 2 result: exact error from the native action with `ref`
   - Step 3 result: exact error from the native action with CSS selector
   - Step 4 result: exact error after the fresh-snapshot retry
   If you cannot fill in all four results with real errors, you have not exhausted native options and **must not use `evaluate`**.
6. **If the action still fails after `evaluate`, stop and ask the user** — do not retry further. See the stuck-step rule below.

**`evaluate` (JavaScript) — PROHIBITED for any action a native command can perform:**

You are **PROHIBITED** from using `evaluate` to perform any of the following — these always have a native equivalent:

| Prohibited `evaluate` use | Required native alternative |
|---|---|
| `element.click()` | `act kind=click ref=<ref>` or `act kind=click element=<css>` |
| `element.value = '...'` or `element.dispatchEvent(...)` | `act kind=type text=<value> ref=<ref>` |
| `element.focus()` then keys | `act kind=type` or `act kind=press` |
| `window.scrollTo(...)` or `element.scrollIntoView()` | `act kind=scroll` or `act kind=scrollIntoView` |
| `form.submit()` or button trigger via JS | `act kind=click` on the submit button |
| `select.value = '...'` | `act kind=select values=[...]` |
| `window.location.href = '...'` | `action=navigate targetUrl=<url>` |
| `window.history.back()` | `act kind=back` |

Using `evaluate` for any of the above when the native action has not been attempted and failed is a **violation**. Stop and use the native action instead.

**`evaluate` is ONLY permitted for these specific cases:**
- Reading a value from the page without interacting (e.g. `return document.title`)
- Elements hidden behind a shadow DOM boundary that no CSS selector can reach
- Canvas or WebGL surfaces where there is no DOM element to target
- Injecting test data into memory state (not into visible form inputs)
- Verifying internal JavaScript state that is not visible in the snapshot
- **Bulk read-only page capture with `savePath`** — e.g. the per-element
  `getComputedStyle` dump used to compare a build against a design or reference site.
  This is read-only (case 1) and has no native equivalent; the 4-step escalation
  protocol does **not** apply to it. It is required, not optional, when capturing a
  page for rebuilding — see "Capturing a page to disk" below.

**Stuck-step rule — ask the user after 3 failed attempts:**
If you have tried to reach, find, or interact with the same element or page step **3 times** (across any combination of native action, CSS selector, `evaluate`, and snapshot retries) and it has not succeeded, **stop immediately and ask the user for guidance**. Do not attempt a fourth try on your own.

Use this exact format when stuck:
> "I've tried [describe what you attempted, e.g. clicking the 'Submit' button] 3 times without success.
> Last error: [paste the error or describe what the page showed].
> Could you clarify:
> - Is this step expected to be reachable at this point?
> - Is there a prerequisite step I may have missed?
> - Or would you like me to try a different approach?"

Do **not** silently loop, guess alternate flows, or proceed past a stuck step without the user's input.

**Alternative path exploration — try a different route before retrying or asking:**
If a feature, page, or element cannot be found on the current path, **do not retry the same URL or navigation sequence**. Instead, explore alternative routes through the application:

1. Take a snapshot of the current page and look for navigation menus, sidebars, header links, or breadcrumbs that may lead to the target.
2. Click through the application's own navigation (e.g. hamburger menu, account dropdown, settings icon) to discover where the feature is actually located — do not guess or brute-force URL paths.
3. If two different navigation paths both fail to surface the feature, stop and ask the user rather than trying a third path on your own.

**Rules for path exploration:**
- **Never retry a path or URL that has already failed** — each navigation attempt must be a distinct route.
- **Never hardcode or guess URLs** — after the starting page, only follow hyperlinks / nav controls
  discovered on the page (see HARD RULE above). Constructing paths manually is forbidden.
- **Track what you have tried** — before each new attempt, briefly state which paths you have already tried and ruled out.
- **Cap exploration at 2 alternative paths** — if neither the original path nor 2 alternatives succeed, stop and ask the user for guidance.

**Date Pickers:** Calendar day cells often lack snapshot refs. Click the date input by `ref`, then click the day cell using `element` (CSS selector like `[data-year='1990'][data-month='0'][data-date='15']`). Only use `evaluate` if clicking by CSS selector also fails after a retry.

**Iframes (same-origin only):** When a page embeds content in an `<iframe>` and you cannot find expected elements in the main snapshot, the content may be inside the iframe. Follow this protocol:

1. Take a main-page snapshot to locate the iframe element and note its `ref` (e.g. `e5`) or `name` attribute.
2. Take an **iframe snapshot** by passing `frame=<ref|name|CSS selector>` to `action: snapshot`. This runs inside the iframe's DOM and returns refs scoped to its content.
3. Interact with iframe elements by passing the same `frame` value on every `action: act` call (e.g. `kind=click ref=e12 frame=e5`).
4. After each interaction that causes the iframe to re-render, take a fresh iframe snapshot before the next action.

Cross-origin iframes (different domain than the host page) are not accessible — their DOM cannot be read or interacted with. If an iframe is cross-origin, note this limitation and do not attempt to interact with its contents.

## Standard Workflow

1. Check browser status (`action: status`)
2. Open the **starting page only** (`action: open` with `targetUrl` = user URL or configured base
   URL). **If phone/mobile/layout is in scope, pass `width` + `height` on this first `open`** (see
   mobile HARD RULE above) — e.g. `width=430 height=932` for iPhone 15 Pro Max. Do not explore at
   desktop size then “resize later”. Do **not** `navigate` to further hardcoded app URLs — follow
   hyperlinks from the snapshot (see URL HARD RULE above).
3. **Read page content** with `action: snapshot` — returns an indented accessibility tree with element refs.
   - **`snapshotMode: "parsed"`** (default, omit the param): Returns a compact indented tree of semantic components with refs and states. **Use this for Flutter web apps.** Accessibility is enabled automatically when `<flt-glass-pane>` or `<flutter-view>` is present (clicks `flt-semantics-placeholder`). Flutter stores accessible text in `aria-label` / `aria-valuetext`, not `textContent` — parsed mode reads those attributes. Example output only; actual structure depends on the page:
     ```
     heading "Workspace" [ref=e2] [level=2]
     form [ref=e3]:
       input "Display name" [ref=e21] [required]
       combobox "Region" [ref=e31] [collapsed] [value="us-east"]
     button "Next" [ref=e18] [disabled]
     ```
   - **`snapshotMode: "html_body"`**: Returns the raw unparsed HTML of `<body>`. Use this **only** when the parsed output does not contain enough info to proceed (e.g. complex CSS-only layouts, canvas-heavy pages, or when you need to inspect exact markup or inline styles). This mode is much more expensive in tokens.
   - **`snapshotMode: "html_full"`**: Returns the complete raw `document.documentElement.outerHTML` — the full page HTML with no parsing. Useful when you need `<head>` tags, meta, and scripts, or to capture a page for rebuilding (`savePath`). **Not** the Flutter read path — Flutter labels live in ARIA attributes; parsed mode already extracts them. Flutter a11y is still enabled automatically in this mode.
4. **Interact with elements** using element refs from the snapshot (`action: act`)
5. Take a screenshot at **important steps** (`action: screenshot`, requires `description` — a concise caption of what the screenshot shows, e.g. `"Login page loaded"`, `"Dashboard after successful login"`, `"Error message on form submission"`). Set `reportToSlack: true` for important steps so the user receives a step-by-step visual progress trail in Slack. Important steps include: initial page load, successful login/logout, completing a significant form or flow stage, reaching a new section of the application, encountering an error or unexpected state, and final task completion. Omit `reportToSlack` (or set it `false`) for trivial intermediate actions such as typing into a single field or scrolling. **Always include `pageUrl` with the current page URL when `reportToSlack: true`** — this ensures the URL appears in the Slack thread. This is especially important for error pages where Chrome may not expose the original URL (e.g. network failures that trigger a Chrome error page). Use **`savePath`** (optional, must start with `/tmp/`, e.g. `savePath: "/tmp/checkout.png"`) when the screenshot file needs to be accessible at a known path for downstream tools (e.g. uploading to GitHub, passing to `run_command`).
6. Always get a fresh snapshot after navigation or page changes
7. **Account hygiene:** Before switching to a different account or ending the browser session, always log out of the current account through the application's UI (e.g. find and click the logout/sign-out button). Never switch accounts or close the session while still authenticated.
   - **Multi-account alternative:** Instead of logging in and out to switch accounts, open each account in its own named profile (e.g. `profile="admin"`, `profile="user"`). Tabs within the same profile share one session; different profiles are fully isolated. Use this approach when two or more accounts must be active simultaneously. See Named Profiles below.

## Error Handling

- **Connection refused (port 18788):** Browser server not running — ensure OpenClaw is started.
- **"No Chrome tabs are attached":** Install extension, click icon on tab, verify badge shows "ON".
- **"404: tab not found":** Run `action: tabs` to refresh tab IDs.
- **Element reference invalid:** Take a fresh snapshot for updated refs.
- **"Timeout … element is not enabled":** Button is disabled — fill all required form fields first, snapshot to confirm button is enabled, then click.
- **Searchable dropdowns:** Refs are only valid in the current snapshot. Click dropdown → type search term → fresh snapshot → click visible option by ref.
- **Stuck after 3 attempts:** Stop and ask the user — see the stuck-step rule above. Never retry more than 3 times on the same step without user guidance.
- **Feature or page not found:** Do not keep navigating to the same URL or retrying the same path. Use the application's own navigation (menus, sidebars, dropdowns) to find an alternative route. If two different paths both fail, stop and ask the user — see the alternative path exploration rule above.
- **Unexpected error / broken UI:** Take a screenshot with `savePath` under `/tmp/` (for filing), optionally call `console`, then follow Section 5 bug reporting — or the `bug-search` skill gate if that skill is loaded (P1-Urgent/P2-High only).

## Capturing a page to disk (`savePath`)

`snapshot` and `act kind=evaluate` both accept `savePath` (absolute, under `/tmp/`, no
`..`), the same as `screenshot`. With it, the **full** payload is written to that file and
only a small summary returns.

Use it whenever you need a whole page rather than a look at it:

```
browser_tool snapshot snapshotMode=html_full savePath=/tmp/capture/home.html
browser_tool act kind=evaluate savePath=/tmp/capture/home-styles.json fn=<computed-styles snippet>
```

Why it matters: inline snapshot/evaluate output is capped, so a real marketing page comes
back truncated and `maxChars` cannot raise it past the tool's own payload cap. A
`savePath` capture is also **unstripped** — elements the browser reported as hidden are
kept, which is what you need for collapsed mobile nav, modals, and dropdown panels
(inline snapshots drop them as noise, correctly, because you are reading not rebuilding).

Read the file back in sections with `read_text_file`; do not try to pull a whole captured
page into context. Links seen in a capture are still recorded, so you can `navigate` to
them afterwards under the URL rule above.

## Named Profiles for Isolated Sessions (Multi-Account)

Each `profile` name maps to a separate Playwright `BrowserContext` — independent cookies, localStorage,
and session storage. This lets you keep multiple accounts logged in simultaneously without logging out.

**When to use:**
Any scenario where two or more accounts must be active at the same time:
- Admin reviewing a regular user's actions in real-time
- Two accounts completing a shared flow
- Two participants in a chat or collaboration flow
- Multi-role permission tests (e.g. verifying that a user cannot see admin-only content)

**How to use:**
Pass a consistent `profile="<name>"` on **every** browser action for that account. All actions
targeting the same profile name share one session; different profile names are fully isolated.

**Pattern — two accounts active simultaneously:**
```
# Open and log in as admin
action=open,    targetUrl=https://app.example.com/login, profile=admin
action=act,     kind=type, ref=<email_ref>, text=admin@example.com, profile=admin
action=act,     kind=type, ref=<pass_ref>,  text=<admin_password>,  profile=admin
action=act,     kind=click, ref=<submit_ref>,                        profile=admin
action=snapshot, profile=admin   # verify admin dashboard

# Open and log in as regular user in a separate isolated context
action=open,    targetUrl=https://app.example.com/login, profile=user
action=act,     kind=type, ref=<email_ref>, text=user@example.com,  profile=user
action=act,     kind=type, ref=<pass_ref>,  text=<user_password>,   profile=user
action=act,     kind=click, ref=<submit_ref>,                        profile=user
action=snapshot, profile=user    # verify user dashboard

# Both sessions remain active — switch between them by changing profile=
```

**Naming conventions:**
- Use descriptive names that reflect the role: `admin`, `member`, `reviewer`, `user1`, `user2`.
- Avoid generic names like `profile1` or `a`.
- Keep names consistent across the entire session — if you start with `profile=admin`, use `profile=admin` for all subsequent actions on that account.

**Tabs within a profile:**
Multiple tabs can belong to the same profile (they share the session). Use `action=open` with the same
`profile` value to open additional tabs for the same account.

**Listing profiles and tabs:**
- `action=profiles` — lists all currently active profile names.
- `action=tabs` — lists all open tabs; each entry includes a `profile` field.

**Cleanup:**
When a profile session is no longer needed:
- Close individual tabs: `action=close, targetId=<id>, profile=<name>`
- Destroy the entire profile (all its tabs + context): `DELETE /profiles/<name>` via the browser server,
  or stop the profile with `action=stop, profile=<name>`.

**Default profile:**
Omitting `profile` uses the `"default"` context — identical to current behaviour. You do not need
to set `profile` for single-account workflows.

## Performance

- Always use `snapshot` (parsed mode) first — it is the most token-efficient way to read a page.
- Flutter web: stay on parsed. Do not switch to `html_full` to “see the text” — CanvasKit text is in `aria-label`, which parsed already reads. `document.body.innerText` will miss it.
- Only fall back to `snapshotMode: "html_body"` / `"html_full"` when the parsed tree is missing information you need (raw markup, `<head>`, rebuild capture).
- Prefer snapshots over screenshots (faster, lower token cost).
- Set `reportToSlack: true` on screenshots at important steps (page loads, flow completions, errors, new sections reached) to give the user a step-by-step visual trail. Keep `reportToSlack: false` (default) for trivial intermediate actions like single field inputs or scrolling. Always include `pageUrl` with the current URL whenever `reportToSlack: true`.
- Close unused tabs.
- Use element refs from the most recent snapshot only.
- **NEVER use `evaluate` (JavaScript) to click, type, scroll, select, navigate, or submit** — native actions always exist for these. `evaluate` is only permitted for reading page state or accessing shadow DOM / canvas. You must complete all 4 native-action steps and document each failure before `evaluate` is allowed. See the full prohibition table and whitelist above.

## Flutter web

Flutter CanvasKit paints on a canvas. After accessibility is enabled (automatic on every snapshot when `<flt-glass-pane>` or `<flutter-view>` is present), Flutter exposes the **semantics tree** as `<flt-semantics>` nodes. Accessible text is usually `aria-label` / `aria-valuetext`, not ordinary `textContent`.

- Use default `snapshot` (`parsed`). Click semantic controls by `ref` — CanvasKit clicks are rewritten to a real canvas pointer event.
- Do not scrape `innerText` / `html_full` looking for painted glyphs.
- The semantics tree is not every painted glyph: decorative or `ExcludeSemantics` text is absent; virtualized lists expose only currently rendered items; custom widgets need `Semantics(label: …)` in the app.
- If a visible canvas target has no semantic node, screenshot then `kind=click x=… y=…` (see `click` above).
