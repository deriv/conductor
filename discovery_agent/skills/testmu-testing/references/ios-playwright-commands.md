# iOS Playwright — Supported Commands (TestMu Automate)

Authoritative allow-list for what a Playwright spec may call when the target platform is
**TestMu Automate iOS** (`browserName: safari`, real iPhone, `isRealMobile: true`). Node SDK
only — see `testmu-testing/SKILL.md` for the yml shape and the `isIosAutomate` gate.

Source: https://www.testmu.com/docs/automate/playwright/playwright-ios/nodejs (TestMu
"Supported Playwright commands for iOS"). If a command is not on this list, treat it as
**unsupported until TestMu documents it** — do not assume it works because it works on
desktop/Android.

## Supported since May

| Command | Description |
|---|---|
| `page.goto(url)` | Open a URL |
| `page.waitForNavigation()` / `page.waitForURL()` | Wait for navigation to complete |
| `page.click(selector)` | Click an element |
| `page.locator(selector)` | Finds an element |
| `page.fill(selector, text)` | Enter text in an input field |
| `page.textContent(selector)` | Retrieve text content of an element |
| `page.title()` | Get the page title |
| `page.isClosed()` | Check if the page is closed |
| `page.context().addCookies(cookies)` | Add cookies for session handling |
| `PageAssertions.toHaveTitle()` | Validate the page title |
| `page.keyboard.press(key)` | Simulate a key press |
| `page.keyboard.type(text)` | Simulate typing |
| `page.reload()` | Reload the current page |
| `page.goBack()` / `page.goForward()` | Navigate browser history |
| `page.focus(selector)` | Focus on an input field |
| `page.hover(selector)` | Hover over an element |
| `locator.click()` | Click on an element |
| `locator.fill()` | Fill a text field |
| `locator.getByText(text)` | Find an element by text content |
| `locator.getByTestId(testId)` | Find an element using test ID |
| `locator.waitFor()` | Wait for an element to be ready |
| `locator.getByPlaceholder(placeholderText)` | Find input fields by placeholder |
| `locator.getByAltText(altText)` | Find elements by alt text (useful for images) |
| `locator.getByTitle(title)` | Locate elements by title attribute |
| `locator.selectOption()` | Select a dropdown option |
| `locatorAssertions.toBeVisible()` | Ensure an element is visible |
| `context.addCookies()` | Add cookies for session persistence |
| `context.cookies()` | Retrieve current cookies |
| `context.clearCookies()` | Clear cookies |
| `Response.url()` | Get the URL of the response |
| `Response.status()` | Get the HTTP status code |
| `Response.request()` | Get the request object linked to a response |
| `Route.request().url()` | Get the intercepted request URL |
| `Route.request().method()` | Get the HTTP method (GET, POST, etc.) |
| `Route.request().resourceType()` | Get the resource type (document, script, etc.) |

## Added August

`Browser.getVersion`, `tap`, `isHidden`, `isVisible`, `boundingBox`, `isEnabled`, `content`,
`waitForFunction`.

## Added October

- `httpCredential`
- `ignoreHTTPSErrors` — only the `false` property value is supported by default.

## Added November

`press`, `check`, `inputValue`, `isChecked`, `newContext`, `newPage`, `uncheck`, `waitForTimeout`.

## Added March 2026

`setExtraHTTPHeaders`, `setNetworkInterceptionPatterns`, `page.addInitScript`,
`page.goto(baseURL, { waitUntil: 'domcontentloaded' })`, `scrollIntoViewIfNeeded`, `.toHaveText()`,
`toBeHidden()`, `.toBeAttached()`, `hover`, `toBeEnabled()`, `clear`, `dblclick`,
`grant.permission`, `httpCredentials`, `contentFrame`, `textContent`, `setViewportSize`, `fulfill`,
`continue`, `abort`, `setInputFiles`, `addScriptTag`, `addStyleTag`, `getAttribute`,
`element.elementHandle()`, `toBeFocus()`, `toBeChecked()`, `not.toBeFocus()`, `not.toBeChecked()`,
`accept`, `dismiss`, `toContainText()`, `toHaveAtttribute()`, `toHaveCount()`, `toBeDisabled()`.

## Added June 2026 — supported with caveats

- **`locator.elementHandles()` / `page.$$()`** — returns all matching element handles as an array.
  Methods that **throw** on a returned handle: `hover()`, `focus()`, `type()`, `innerText()`,
  `selectOption()`, `isVisible()`, `isEnabled()`, `isHidden()` — use `page.locator()` instead.
  `isDisabled()` and `isEditable()` are **not implemented** (return an unsupported-command error).
  `getAttribute()` on a missing attribute **throws** instead of returning `null` (desktop
  behavior). Extra arguments to `evaluate(fn, arg)` are **not forwarded**. `dispose()` is a no-op.
  `handle.$(selector)` searches the **whole document**, not the handle's subtree. Methods that do
  work on a returned handle: `click()`, `textContent()`, `getAttribute()`, `boundingBox()`,
  `evaluate(fn)`, `fill()`.
- **`page.on('console')`** — listens for console messages emitted by the page.
- **`response.json()`** — parses the response body as JSON.
- **`response.body()`** — returns the response body as a `Buffer`. On an unsupported path the
  client receives **no error**; empty/204 responses may return an empty string instead of throwing.
- **`page.waitForEvent('response')`** — waits for the response event. On an unsupported path the
  client receives **no error**.
- **`response.headersArray()`** — returns headers as `{name, value}[]`. Multi-value headers,
  especially `Set-Cookie`, are **merged into a single entry** — use `context.cookies()` for the
  full cookie list.
- **`response.securityDetails()`** — SSL/TLS details. `subjectName`, `validFrom`, `validTo` may be
  empty/absent. Only `protocol` (e.g. `"TLS 1.3"`) is reliable.
- **`response.serverAddr()`** — server IP/port. Returns `null` for cached responses. The IP may
  reflect the TestMu network hop, not the origin server.
- **`expect(page).toHaveURL()`** — may **fail after cross-domain navigation** and can **hang**
  under concurrent navigation. Predicate form requires Playwright client **1.51+**.
- **`locator.ariaSnapshot()`** — cannot snapshot iframe elements. `expect(locator).toMatchAriaSnapshot()`
  is **not supported**. Output format matches an older Playwright format and may differ from
  newer baselines.
- **`browserContext.storageState()`** — saving captures `localStorage` for the current origin,
  cookies for the current domain, and IndexedDB best-effort. Restoring via
  `newContext({ storageState })` restores **`localStorage` only, not cookies** — do not rely on
  this to persist/replay auth cookies. Cross-domain cookie restore is **not shipped**.
- **`expect(locator).toHaveCSS()`** — asserts a locator's CSS property value.
- **`locator.count()`** — exotic/compound selectors may have edge cases from selector translation.
- **`type(text, { delay })`** — delay timing is approximate on real devices.
- **`context.request.get()` / `context.request.post()`** — supports binary `Buffer` request
  bodies. `maxRetries` is accepted without error but the request executes **once, no retry**.
- **`browser.newContext({ timezoneId })`** — validates the IANA timezone id and injects a
  page-realm JS shim overriding `Intl.DateTimeFormat`, `getTimezoneOffset`, local `Date` getters,
  and `toLocale*`/`toString`. Applies to the **page's JS realm only** — Web Workers are
  unaffected (use the `testmu.timezone` capability for device-level timezone instead).

## Added July 2026 — supported with caveats

- **`page.evaluateHandle()`** — `elementHandle.evaluateHandle()` called with an element argument
  returns `null`; use page-level `page.evaluateHandle()` instead.
- **`jsHandle.jsonValue()`** — value is cached **once at serialization time**; re-reading after the
  page mutates the object returns the **stale** value. `ElementHandle.jsonValue()` called directly
  on a DOM node **throws** instead of returning `null` (desktop behavior).
- **`jsHandle.getProperty(propertyName)`** — same staleness caveat as `jsonValue()`. Retrieving
  large properties (e.g. `innerHTML`/`outerHTML`) may fail due to Appium return size limits.
- **`page.touchscreen.tap(x, y)`** — the resulting click event has `isTrusted: false`; handlers
  checking `event.isTrusted === true` will not fire. Closed shadow DOM elements and cross-origin
  iframe elements use the untrusted tap path.
- **`locator.selectText()`** — does not focus the element. On iOS Safari the visible highlight only
  paints when focused — call `.focus()` before `selectText()` to make the selection visible.
- **`expect(page).toHaveScreenshot()` / `expect(page).toMatchSnapshot()`** — `page.screenshot({ fullPage: true })`
  works, but `toHaveScreenshot({ fullPage: true })` is **rejected**. `omitBackground: true` is
  accepted without error but **silently ignored** on iOS. `animations: 'disabled'` and
  `caret: 'hide'` are CSS approximations, not native suppression. Known issue: capture may
  intermittently time out in long/screenshot-heavy sessions (fix in progress).
- **`page.waitForLoadState('networkidle')` / `page.goto(url, { waitUntil: 'networkidle' })`** —
  waits for no active network connections for ≥500ms. `frame.waitForLoadState('networkidle')`
  reflects **whole-page** network state, not the individual iframe's. (Still prefer
  `domcontentloaded` per the Avoid TIMEOUT rule in the parent skill — `networkidle` is supported,
  not recommended, for marketing / real mobile Safari.)

## Known-unsupported (do not attempt on iOS Automate)

From the parent skill's Platform API support table — second tab/window/context, `waitForEvent('popup')`
assuming a new page, `evaluateAll`/`evalOnSelectorAll`, libraries that need those (e.g.
`@axe-core/playwright` `AxeBuilder.analyze()`), `isDisabled()`/`isEditable()` on element handles
(see June 2026 caveats), and the iOS-forbidden yml caps `console` / `geoLocation` /
`resolution` / `playwrightLogs`.
