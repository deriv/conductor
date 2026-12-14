---
name: testmu-testing
description: >-
  Run web and native-app tests on TestMu cloud via Playwright Node SDK + MCP. ALWAYS
  clone {QUALITY_AUTOMATION_REPO} first for your-app.com web work; {MOBILE_APP_REPO}
  for the primary native mobile app; {SECONDARY_APP_REPO} for the secondary native mobile app. Mobile web: author/heal on TestMu Windows Chrome +
  phone CSS viewport; real device is final cloud-pass only (isRealMobile: true,
  unquoted scalars). No /tmp greenfield Playwright. No Live sessions.
---

# TestMu Testing — web & mobile apps

Cloud TestMu validation (web layout, native apps, SmartUI, accessibility) via `testmu_*`
MCP. Local `browser_tool` explores/triages only — never the cloud verdict. **No Live sessions.**

## HARD RULE — phases (do not mix)

| Phase | Where | What |
|-------|--------|------|
| **Write / edit / heal** | Automate **Windows + Chrome** (`platform: Windows 11`, `browserName: chrome`, `browserVersion: latest`) + phone CSS viewport in Playwright | Script iteration — not final device verdict |
| **Explore / selectors** | `browser_tool open` with phone `width`+`height` (table below) then `snapshot` | Locators from live DOM — never invent |
| **Final cloud pass** | Requested real device: `platform` + `deviceName`/`platformVersion`/`browserName` + `isRealMobile: true` | Validation only after script is stable |

**FORBIDDEN:** real iPhone/Android Automate for script edits; quoted yml scalars; `open` without
both viewport dims when a phone is named; `/tmp/testmu-*` Playwright projects; Live tools;
App Automate for website-on-phone; treating local Playwright as the BS pass.

Do **not** leave `test.use({ ...devices['iPhone…'] })` on real-device runs. Authoring = CSS
viewport only (no device presets — they add geolocation and fight Automate).

### Viewport table (`browser_tool` + Playwright authoring)

| Requested device | `width` × `height` |
|------------------|--------------------|
| iPhone 15 Pro Max / 17 Pro Max | `430` × `932` |
| iPhone 15 / 15 Pro | `393` × `852` |
| Samsung Galaxy S24 | `360` × `780` |

Example: `browser_tool open targetUrl=<STARTING_PAGE> width=430 height=932`
(`STARTING_PAGE` = user-provided URL or configured `DISCOVERY_*_BASE_URL` — never invent deep links.)

## HARD RULE — never hardcode application URLs (starting page only)

Applies to **both** the TestMu Automate path and any local `browser_tool` triage used
alongside it. Same rule as core instruction Section 1a.7 / `web-discovery`:

- The **only** app URL you may hardcode in `browser_tool open`/`navigate` or Playwright
  `page.goto` is the **starting page** (user URL or `DISCOVERY_PRODUCTION_BASE_URL` /
  `DISCOVERY_STAGING_BASE_URL`).
- After that first load, reach every other page by **clicking hyperlinks / nav controls** from
  the live page (snapshot refs). Prefer click over typed `navigate` / path concatenation.
- If `navigate` / `page.goto` is unavoidable, the URL MUST be an `href` you just read from the
  page — never invent `/login`, `/checkout`, `/settings`, etc., and never paste remembered deep links.
- Specs under `playwright/tests/` must `goto` the starting page (or a URL actually reached via
  hyperlinks during exploration), then drive the UI with locators — not a chain of hardcoded paths.

**Wrong:** `page.goto("https://your-app.com/checkout/pay")` or `open` that deep path after opening home.
**Correct:** `goto`/`open` starting page → click Checkout / Pay link → assert on destination.

## HARD RULE — clone the selected target repo first

No `/tmp/testmu-*` Playwright workspace. Public-only means **no login/signup** — still clone.

| Product surface | Repository |
|-----------------|------------|
| **Web app** (public pages and authenticated app, e.g. your-app.com) | `{QUALITY_AUTOMATION_REPO}` |
| **Primary native mobile app** (`com.your-org.app`) | `{MOBILE_APP_REPO}` |
| **Secondary native mobile app** (`com.your-org.secondary`, if configured) | `{SECONDARY_APP_REPO}` |

`clone_repository("https://github.com/<selected-owner/repo>.git")` provisions root `.env` and
`playwright/.env.*` — **never** `write_file` / `touch` / shell-redirect those (blocked).
For your-app.com, load `quality-automation-knowledge` and read `knowledge/` from the clone.

## HARD RULE — npm / Node.js only

| Required | Forbidden |
|----------|-----------|
| `detectedLanguage: nodejs`; Playwright `@playwright/test` in clone | `python` / `java` / `ruby` / `csharp`; pip / pytest |
| App Automate native: `mocha` / `webdriverio` / `jest` / `cucumberJs` | `behave` / `robot` / `testng` |

## HARD RULE — `@playwright/test` exact `1.61.0`

TestMu's server environment is not compatible with 1.62.x yet. Pin
`@playwright/test` to **exact** `1.61.0` — no `^`/`~` ranges, no `@latest`,
no `1.62.x`.

```json
"@playwright/test": "1.61.0"
```

After clone (and **before** `npm install` / SDK run): if `package.json` has any
other spec, run `npm install --save-exact @playwright/test@1.61.0`. If you set
`playwrightClientVersion`, use `1.61.0` — never `1.latest`.

Run the clone-local wrapper, never global `npx playwright-node-sdk`:

```bash
node_modules/.bin/playwright-node-sdk playwright test playwright/tests/<module>/ --workers=1 --retries=0
```

If the wrapper cannot load Playwright internals (`Cannot find module 'playwright'`,
missing `configLoader.js` / `projectUtils.js`), pin `@playwright/test@1.61.0` and
re-run the **local** binary. Do **not** grep SDK `helper.js`.

## Mandatory order (sole numbered playbook)

1. `testmu_check_configuration` → require `mcp_configured` + `server_ready`.
2. Resolve target repo (table above) → `clone_repository("https://github.com/<selected-owner/repo>.git")`
   unless already cloned.
3. Load `quality-automation-knowledge` (your-app.com) or `playwright-generator` / `playwright-pom` /
   `playwright-core` (including home-app-structure for `{QUALITY_AUTOMATION_REPO}`).
4. **DOM explore (required when phone named):** load `web-discovery` → **must** call
   `browser_tool` with `action=open`, `targetUrl=<STARTING_PAGE only>`, **and both** `width`+`height`
   from the viewport table (e.g. iPhone 15 Pro Max: `width=430` `height=932`). Then `snapshot`
   (+ `screenshot` if layout). Follow hyperlinks for further pages — never hardcode deep URLs
   (URL HARD RULE above). `open`/`start` without both dims is rejected. Never real-device Automate
   to edit.
5. Write modular specs under `playwright/tests/<module>/verify-*.spec.ts` in the **clone**
   (layout → `playwright/tests/layout/`). Prefer fixtures import. One page/scenario per file;
   Automate-ready: one `test()` / single context (see Single BrowserContext). Set CSS viewport;
   no `devices[…]` presets.
6. **Author/heal:** `lambdatest.yml` Windows Chrome shape → SDK/MCP Automate with phone
   viewport. Iterate here until stable. **Writes with `deviceName` before a Windows Chrome
   authoring yml/MCP setup are rejected** (`AUTHORING_WINDOWS_CHROME_REQUIRED`).
7. SDK: `run_command` with only `BASE_URL` in `env_vars` (hunt starting page).
   Code-executor injects TestMu credentials and LambdaTest SDK aliases automatically.
   Never probe, pass, print, or write credentials.
8. Strip Playwright geolocation (see Geolocation).
9. Single-context gate; prefer `--workers=1` (no `--project=…`).
10. **Final pass:** for each user-requested device, set `platforms` to that device (unquoted +
    `isRealMobile: true`) and run Automate. **Test-run yml only:** `|platforms| ≤
    parallelsPerPlatform` (default `parallelsPerPlatform: 1` → one platform per build) so the
    build does not serialize extra platforms and drag wall time. MCP setup may still batch ≤2
    devices for writing caps — before each SDK run, shrink `platforms` to the parallel cap.
    Allowed only after step 6 Windows authoring.
11. After all devices finish → **ask** about PR (see PR gate). Never push until user says yes.
12. **Before push:** rewrite `lambdatest.yml` `platforms` to **all** user-requested devices
    (complete matrix — this push yml is **not** bound by the test-run parallel cap), then push.
    Do not commit a single-device leftover from the last test run.
13. **Never push TestMu logs.** SDK writes `log/` (or `logDir` from yml). Before any
    TestMu-related edit/PR in the clone, ensure `.gitignore` includes `log/` (and custom
    `logDir` if set). Delete existing `log/` before push — do not commit SDK logs.

**After `specs/plan.md`:** immediately begin Phase 2 in the same turn — do not stop for plan/script
confirmation. Only the post-cloud PR ask is allowed mid-stop.

If user has not chosen TestMu vs `browser_tool`, ask which path; `browser_tool`-only → do
not load this skill.

## Product routing (HARD)

| Target | Tool | Dashboard |
|--------|------|-----------|
| Website / layout (any device incl. named phone) | `testmu_setupTestMuAutomateTests` then `node_modules/.bin/playwright-node-sdk playwright test` | automation.lambdatest.com |
| Custom native `.apk`/`.ipa`/`lt://` | `testmu_upload_app` then `mobile_tool` (`project` + custom_id) | appautomation.lambdatest.com |
| Your Org production native app | `mobile_tool` start with the uploaded Your Org custom id; launch and assert directly | appautomation.lambdatest.com |
| Espresso / XCUITest suite | `testmu_runAppTestsOnTestMu` | appautomation.lambdatest.com |

Website-on-phone → **Web Automate only**. Never invent `.ipa` for public URLs. Windows Chrome is for
**authoring**; final pass stays on the named phone (do not abandon final phone after
`Could not find device` — fix yml/catalog instead).

## MCP vs local

**Authoritative pass/fail** = SDK run + `testmu_*` (`getAutomationTestDetails` / `fetchRCA` / `fetchAutomationScreenshots`).

| Forbidden | Why |
|-----------|-----|
| `browser_tool` / `run_playwright_script` / bare `npx playwright test` as cloud pass | Local ≠ BS matrix |
| Invented paths like `playwright-testmu-sdk.config.ts` | Use the clone’s real config / `playwright.bs.config.ts` if present |
| `--project=webkit\|chromium\|…` with SDK | SDK invents Automate project names; local names → `Project(s) "webkit" not found` |
| Exit **124** / **-15** / timeout as cloud fail | Local wait/SIGTERM — poll MCP build status first |
| Re-run SDK when output is only `npm notice` | Thin local output — use MCP RCA/logs first |
| `curl` TestMu REST as a cloud pass/fail; creds in MCP args or `run_command` `env_vars`; `printenv`/`env`; `node -e` env probes; `cat …/.env*`; credential-injection scripts | Credentials are injected by code-executor. Scripted verdict = MCP + yml. Interactive native discovery is `mobile-discovery` (not this skill). |
| Live tools; App Automate for website-on-phone | Wrong product |

| Allowed | Notes |
|---------|-------|
| Clone + file tools under clone; `npm install` | Required workspace |
| `node_modules/.bin/playwright-node-sdk playwright test playwright/tests/<module>/ --workers=1 --retries=0` (no `--project`) via `run_command` with `BASE_URL` only | One build for modular folder; single file only when healing; never global `npx playwright-node-sdk` |
| `browser_tool` at phone viewport for explore/triage | Not cloud verdict |
| `/tmp` for triage screenshots / native binaries only | Not Playwright roots |

## SDK Playwright run — executor-managed credentials

Code-executor provides `TESTMU_*`, `LT_*`, and `LAMBDATEST_*` credentials to every
SDK subprocess. The agent must pass only `BASE_URL` via `run_command` `env_vars` so
the run never silently inherits a wrong clone `.env` default:

| Env var | Purpose |
|---------|---------|
| `BASE_URL` | **Hunt starting page** — user/prompt URL, else `DISCOVERY_PRODUCTION_BASE_URL` (or staging when requested). Never invent a product host; never omit this and hope the clone `.env` is right |

**Precedence for `BASE_URL`:** hunt/user prompt URL > `DISCOVERY_*` settings > clone-file
default. The SDK `env_vars` value always wins for that process — set it explicitly on **every**
Automate run (authoring and final matrix), for **every** hunt type / repo / site.

**How to run:** `run_command(command=[…], working_directory=<clone>, env_vars={
  "BASE_URL": "<hunt starting page>"
})`. `lambdatest.yml` must contain `user: ${LT_USERNAME}` and
`accessKey: ${LT_ACCESS_KEY}` (SDK requirement). Do **not** put literal secrets
in tool arguments, argv, `export`, `npx setup`, yml, or agent-written files.
Never inspect creds with `printenv`, `env`, `node -e`, `echo`, or `.env` reads.
If the SDK reports missing credentials after `testmu_check_configuration`
succeeds, stop and report an executor configuration fault; do not create
credential-check or credential-injection scripts.

Source: https://www.testmuai.com/support/docs/playwright-sdk/

## Local triage (`browser_tool`)

Load `web-discovery` first (includes the never-hardcode-URL HARD RULE). Triggers: pre-author/pre-edit
(mandatory for website/layout), locator failure, layout overflow, console/network, flaky timing,
unclear BS logs. Always match viewport table. Open **starting page only**, then follow page
hyperlinks. After fix → heal on **Windows Chrome** Automate, then final real-device pass. Native App
failures → BS debug tools, not `browser_tool`. Label local findings as reproduction only.

## Defaults

| Setting | Value |
|---------|-------|
| Starting page (only hardcoded app URL) | User URL, else `DISCOVERY_PRODUCTION_BASE_URL` (or staging when requested). Public marketing default when unset: production base — never invent deep paths |
| Workspace | Clone → `playwright/tests/` |
| Language / framework | `nodejs` / Playwright |
| Web Automate (layout) / Web home-app / SmartUI project | `your-org-layout` / `your-org-home-app` / `your-org-home-percy` |
| Native App Automate project | `your-org-mobile-app` |

Public-only: no signup/login/OTP; still clone; layout specs under `playwright/tests/layout/`.

## Devices

### HARD RULE — `lambdatest.yml` devices: test per parallel, push full matrix

| Phase | `platforms` may be | Must not |
|-------|--------------------|----------|
| **Authoring / heal** | Windows Chrome only; `|platforms| ≤ parallelsPerPlatform` | Real-device entries; more platforms than parallels |
| **Per-device cloud test** | User-requested device(s) with `|platforms| ≤ parallelsPerPlatform` (default 1 → **one** device) | Skip a named device forever; pack the full matrix into one test build |
| **Before `push_files` / PR** | **Every** device / browser the user asked to test (full matrix OK — **not** capped by parallels) | Leave a single-device or partial matrix in the committed yml |

**HARD — test-run builds only:** before every SDK Automate run used to author/heal/validate
scripts, ensure `len(platforms) ≤ parallelsPerPlatform`. Extra platforms beyond that value run
**serially inside one build** and inflate wall time. Default `parallelsPerPlatform: 1` → at most
**one** `platforms` entry per test build. Raise `parallelsPerPlatform` only when you intentionally
want that many platforms in the **same** test build (and have the plan parallel slots).

This cap applies to **testing** `lambdatest.yml` only — **not** the final committed /
pre-push matrix (step 12), which must list every user-requested device regardless of
`parallelsPerPlatform`.

During Automate runs you **may** rewrite `lambdatest.yml` to a **specific device** (or up to
`parallelsPerPlatform` devices) so each cloud pass stays within the parallel budget. When the
user named several devices, run them in successive builds this way — that is expected.

**Before pushing to the repository** (and before the PR), rewrite `platforms` so it lists the
**complete** user-requested matrix again — not a subset, not “batch 1 only,” not the last
device you tested. Read the yml and confirm every named device is present, then push.

| Required at push time | Forbidden at push time |
|-----------------------|------------------------|
| Full user-requested matrix under `platforms` | Pushing while yml still has only the last tested phone |
| Each mobile entry: unquoted scalars + `isRealMobile: true` | Writing only the current test-run slice and never merging the rest before push |

MCP setup still accepts **max 2 devices per call** — that is an MCP write limit, **not** a
license to run 2 platforms in one SDK build when `parallelsPerPlatform: 1`. After MCP setup /
before every SDK run: shrink `platforms` to `|platforms| ≤ parallelsPerPlatform`, then fix
quotes / missing `isRealMobile` (or switch platforms for authoring vs final / per-device phase).
Prefer MCP `devices` objects over hand-written yml. **MCP JSON quotes are OK; `lambdatest.yml`
must never.** Merge all test-run slices into one complete `platforms` list **before push**.

### Pre-run / pre-push checklist

1. Authoring → Windows Chrome platforms only + phone CSS viewport in specs;
   `|platforms| ≤ parallelsPerPlatform`.
2. Per-device final test → `platforms` capped at `parallelsPerPlatform` (default: **one** device,
   unquoted + `isRealMobile: true`); repeat until every user-requested device has been cloud-tested.
3. After MCP setup → read/patch `lambdatest.yml` before run (quote/`isRealMobile` fixes **and**
   shrink platforms to the parallel cap).
4. **Before `push_files` / PR** → rewrite `platforms` to the **full** user-requested matrix
   (ignore the test-run parallel cap here); verify every named device is present; strip secrets;
   then push.

Default Web Automate matrix if unspecified: Vivo Y22, iPhone 17 Pro Max,
Windows 11 Chrome latest, macOS Sequoia pw-webkit 26.5. Test with
`|platforms| ≤ parallelsPerPlatform` — default one device/engine per build; full
matrix must be in yml before push — MCP may write multiple then you shrink before
the SDK run.

MCP `devices` examples (JSON quotes OK here only). `osVersion` in this JSON is the
MCP field — the SDK writes it as `platformVersion` in `lambdatest.yml`:

```
[{ "platform": "windows", "osVersion": "11", "browser": "chrome", "browserVersion": "latest" }]
[{ "platform": "os x", "osVersion": "Sequoia", "browser": "pw-webkit", "browserVersion": "26.5" }]
[{ "platform": "ios", "deviceName": "iPhone 17 Pro Max", "osVersion": "26.0", "browser": "safari" }]
[{ "platform": "android", "deviceName": "Vivo Y22", "osVersion": "14", "browser": "chrome" }]
```

## Official docs (yml / caps)

| Topic | URL |
|-------|-----|
| Playwright Node SDK (`lambdatest.yml`) | https://www.testmuai.com/support/docs/playwright-sdk/ |
| Playwright iOS | https://www.testmuai.com/support/docs/playwright-ios-device/ |
| Playwright iOS command allow-list | `references/ios-playwright-commands.md` |
| Playwright Android | https://www.testmuai.com/support/docs/playwright-android/ |
| HyperExecute real devices | https://www.testmuai.com/support/docs/playwright-real-device-on-hyperexecute/ |
| Device catalog | https://www.testmuai.com/list-of-real-devices |

**Facts:** Node SDK only for Playwright iOS; bare mobile scalars + `isRealMobile: true`; iOS does
**not** support `playwrightLogs` / `console` / `resolution` / `geoLocation`; `console`
OK on Chrome Desktop/Android only; run via `npx playwright-node-sdk playwright test` from clone
(`--workers=1`); Node **v16.20.1+**; desktop = `platform` (e.g. `Windows 11` / `macOS Sequoia`)
+ `browserName` + `browserVersion`; mobile = `platform` (`android`/`ios`) + `deviceName` +
`platformVersion` + `isRealMobile: true`. Optional `playwrightClientVersion: 1.61.0` (never
`1.latest` / `1.62.x`). Prefer catalog `platformVersion` (e.g. `17` not invented `17.0`). Always
set top-level `idleTimeout` in yml (TestMu max 300; hub default ~90s). When
`TESTMU_IDLE_TIMEOUT` is configured, `testmu_yml_normalize` injects that value if the key is
missing — do not rely on normalize alone; write it in authored yml.

### Platform API support (runtime — not just yml caps)

Unsupported **yml caps** (above) are separate from unsupported **Playwright runtime APIs**.
Gate by platform capability (project name / Automate env), **not** by a hardcoded device model.

**HARD RULE — iOS Automate specs use only TestMu-supported Playwright commands.** Before
writing or healing a spec that runs against `browserName: safari` / a real iPhone, check
`references/ios-playwright-commands.md` (full allow-list + per-command caveats, synced from
TestMu's iOS support page). A command not on that list is unsupported until TestMu
documents it — do not assume desktop/Android behavior carries over. If the plan needs an
unsupported command (or one of the caveats changes expected behavior, e.g. `getAttribute()`
throwing instead of returning `null`, or `storageState()` not restoring cookies), gate it with
`test.skip(isIosAutomate, …)` and use the listed native alternative instead of guessing.

| Platform | Must not use in specs | Prefer instead |
|----------|----------------------|----------------|
| Playwright **iOS** Automate | Second tab/window/context; popup/`waitForEvent('popup')` that assumes a new page; batch evaluate (`evaluateAll` / `evalOnSelectorAll`); libraries that need those (e.g. `@axe-core/playwright` `AxeBuilder.analyze()` — opens a 2nd tab and batch-evaluates) | Layout/role asserts; `testmu_getAccessibilityReport` for WCAG; axe only on desktop Chrome / Android Chrome |
| All Automate | Extra `browser.newContext()` beyond the single shared context | One context / one `test()` (see Single BrowserContext) |

**`target=_blank`:** iOS Safari may open the link in the **same** tab. Specs that expect a new
page must branch: if a popup appeared, assert there; else assert on the current page after
navigation — never assume a second tab.

Gate example (detect Automate iOS via project/env your config already exposes — not a phone name):

```typescript
test.skip(isIosAutomate, "unsupported Playwright API on TestMu iOS driver");
```

Signatures `Unsupported Playwright command …` / `Only one browser tab` → **platform limitation**
(never file as a product a11y/UI bug).

## `lambdatest.yml` reference

Prefer MCP-written yml. Never mix Web vs App Automate shapes.

**Credentials + target:** YAML must include `user: ${LT_USERNAME}` and
`accessKey: ${LT_ACCESS_KEY}` (SDK reads those keys; env alone is ignored).
Code-executor sets `LT_*` from `TESTMU_*`. Pass only `BASE_URL` through
`run_command` `env_vars`. Never write literal secrets.

**HARD — never double-quote `deviceName` / `platformVersion` / `browserName`.**

**HARD — mobile device → `isRealMobile: true`.** Any `platforms` entry with a phone/tablet
(`deviceName`, iOS, or Android) **must** include `isRealMobile: true`. Desktop / Windows Chrome
authoring entries must **not** set it. Never write leftover `realMobile` — the SDK key is
`isRealMobile`.

```yaml
# WRONG — quoted scalars, leftover osVersion/realMobile, missing platform
platforms:
  - deviceName: "iPhone 15 Pro"
    osVersion: "17"
    browserName: safari

# CORRECT (final real-device / any mobile) — Playwright SDK lambdatest.yml
platforms:
  - platform: ios
    browserName: safari
    deviceName: iPhone 15 Pro
    platformVersion: 17
    isRealMobile: true
```

Always: `network: false`, `console: false`, `video: true`, `visual: true`, `idleTimeout: 300`.
Omit iOS-unsupported caps (`console`, `geoLocation`, `resolution`).

| Product | yml must have | must not |
|---------|---------------|----------|
| Web mobile | `platform` + `deviceName` + `platformVersion` + `browserName` + `isRealMobile: true` | `app:`; leftover `realMobile` / `osVersion` |
| Web desktop / authoring | `platform: Windows 11` + `browserName: chrome` + `browserVersion: latest` | phone `deviceName` / `isRealMobile` |
| App Automate | `app:` + `deviceName` + `platformVersion` + `platformName` + `isRealMobile: true` | desktop browser shape |

### Authoring — Windows Chrome

```yaml
user: ${LT_USERNAME}
accessKey: ${LT_ACCESS_KEY}
projectName: your-org-layout
build: your-org-layout-author-windows-chrome
framework: playwright
parallelsPerPlatform: 1
idleTimeout: 300
network: false
console: false
video: true
visual: true
commandLog: true
autoHeal: true
playwrightConfigOptions:
  testDir: playwright/tests
platforms:
  - platform: Windows 11
    browserName: chrome
    browserVersion: latest
```

### Final — iPhone

```yaml
user: ${LT_USERNAME}
accessKey: ${LT_ACCESS_KEY}
projectName: your-org-layout
build: your-org-public-pages-iphone17promax
framework: playwright
parallelsPerPlatform: 1
idleTimeout: 300
network: false
console: false
video: true
visual: true
commandLog: true
autoHeal: true
playwrightConfigOptions:
  testDir: playwright/tests
platforms:
  - platform: ios
    browserName: safari
    deviceName: iPhone 17 Pro Max
    platformVersion: 26.0
    isRealMobile: true
# NEVER on iOS Playwright: console, geoLocation, resolution, playwrightLogs
```

Multi-device: during cloud **testing** keep `|platforms| ≤ parallelsPerPlatform` (with default
`parallelsPerPlatform: 1`, that is a **single-device** yml — examples above). Do **not** put the
full matrix into one test build. **Before push**, list **every** user-requested device under
`platforms` (HARD RULE above — push matrix is uncapped); every mobile entry still needs
`isRealMobile: true`. `build` identifies the matrix (static across retries of the same build).

### Final — Android

```yaml
user: ${LT_USERNAME}
accessKey: ${LT_ACCESS_KEY}
projectName: your-org-layout
build: your-org-layout-vivo-y22
framework: playwright
parallelsPerPlatform: 1
idleTimeout: 300
network: false
console: false
video: true
visual: true
commandLog: true
autoHeal: true
playwrightConfigOptions:
  testDir: playwright/tests
platforms:
  - platform: android
    browserName: chrome
    deviceName: Vivo Y22
    platformVersion: 14
    isRealMobile: true
```

### Final — multi-device (committed / pre-push matrix)

Default Web Automate matrix when the user does not name devices (also in
`device-matrix.md`). When the user names more than one device, the yml you **push**
must list **all** of them (do not leave only the last tested device). While
**testing**, keep `|platforms| ≤ parallelsPerPlatform` (default 1 → single-device
ymls above) — restore this full matrix before `push_files` (push yml is **not**
limited by the test-run parallel cap):

```yaml
user: ${LT_USERNAME}
accessKey: ${LT_ACCESS_KEY}
projectName: your-org-layout
build: your-org-layout-default-matrix
framework: playwright
parallelsPerPlatform: 1
idleTimeout: 300
network: false
console: false
video: true
visual: true
commandLog: true
autoHeal: true
playwrightConfigOptions:
  testDir: playwright/tests
platforms:
  - platform: android
    browserName: chrome
    deviceName: Vivo Y22
    platformVersion: 14
    isRealMobile: true
  - platform: ios
    browserName: safari
    deviceName: iPhone 17 Pro Max
    platformVersion: 26.0
    isRealMobile: true
  - platform: Windows 11
    browserName: chrome
    browserVersion: latest
  - platform: macOS Sequoia
    browserName: pw-webkit
    browserVersion: 26.5
```

Desktop-only multi-browser matrix may add macOS Safari etc. Mobile-web authoring/heal always uses
**windows + chrome**, not macOS webkit.

### App Automate native

**Before writing Appium specs, explore the app screen-by-screen first:** load `mobile-discovery`
and **`mobile_tool` start** a session (look, tap, type, swipe, screenshot) to locate selectors, confirm screen
structure, and identify navigable flows. This is the native counterpart to step 4 (DOM explore
via `web-discovery`) on the web path — do not skip it when the app structure is unfamiliar.

```yaml
user: ${LT_USERNAME}
accessKey: ${LT_ACCESS_KEY}
app: lt://<app-id>
platforms:
  - platformName: android
    deviceName: Google Pixel 9
    platformVersion: 15.0
    isRealMobile: true
parallelsPerPlatform: 1
```

### Geolocation

Before every Automate run, **strip Playwright geo** from clone config/fixtures/specs:
`geolocation`, `permissions: ['geolocation']`, `setGeolocation`, `grantPermissions(['geolocation'])`.

Leaving it causes:
`newContext … expectedValue of geolocation: "{}" does not match providedValue: {"longitude":0,"latitude":0}`

Do not “fix” with `{longitude:0,latitude:0}` or yml `geoLocation` unless user asked for IP country
(**desktop/Android Chrome only** — never Playwright iOS).

Optional IP country: top-level `geoLocation: <ISO2>` after strip. Codes: AL AD AR AM AU AT AZ BH
BD BY BE BA BR BG KH CA CL CN CO CR HR CW CY CZ DK DO EC EG SV EE FI FR GE DE GR GT HN HK HU IS
IN ID IE IM IL IT JM JP JO KZ KE KW KG LV LB LT LU MY MT MX MD MN MA NL NZ NI NG NO OM PK PA PY
PE PH PL PT PR QA RO RU SA RS SG SK SI ZA KR ES SE CH TW TZ TH TN TR UA AE GB US UY UZ VE VN.

## Single BrowserContext (Automate)

Only **one** `BrowserContext` per Automate session. Empty `contexts()` in `beforeAll` is normal —
create once: `contexts()[0] ?? await browser.newContext()` (no options). Prefer **one `test()`**
with `{ page }`. Multiple tests → `serial` + shared page with `async () =>` (not `{ page }` —
fixture still calls `newContext` per test even in serial).

```typescript
import { test, expect } from "@playwright/test";
import type { Browser, Page } from "@playwright/test";

test.describe.configure({ mode: "serial" });
let page: Page;

async function sharedPage(browser: Browser): Promise<Page> {
  const context = browser.contexts()[0] ?? (await browser.newContext());
  return context.pages()[0] ?? (await context.newPage());
}

test.beforeAll(async ({ browser }) => {
  page = await sharedPage(browser);
});

test("VERIFY homepage header", async () => {
  // BASE_URL is mandatory in run_command env_vars. Never silently fall back to
  // a relative URL or a clone-provided environment default.
  const startUrl = process.env.BASE_URL;
  if (!startUrl) throw new Error("BASE_URL is required for TestMu runs");
  const response = await page.goto(startUrl, { waitUntil: "domcontentloaded" });
  expect(response, "starting page returned no navigation response").not.toBeNull();
  expect(response!.status(), "starting page HTTP status").toBeLessThan(400);
  await expect(page.getByRole("banner").first()).toBeVisible();
});
```

Apply this initial-navigation gate to every generated Automate spec. A missing response or HTTP
error is navigation/environment evidence, not a selector regression; fetch MCP RCA/screenshots
before changing locators. Keep later navigation hyperlink-driven per the URL hard rule.

**FORBIDDEN on Automate:** second `newContext()`; `{ page }` after shared context;
`newContext(testInfo.project.use)` / geolocation / device presets; **hardcoded deep app URLs**
(only starting page + hyperlink-driven navigation — see URL HARD RULE). Run
`--workers=1 --retries=0`; directory once (avoid per-file `build` cold starts ~20–30s);
omit `--project`. Before MCP: `search_files` for extra `{ page }` / `newContext`.

### `Only one browser context is allowed` — root-cause the imported fixtures file first

This error means **something already created a context** before your spec's shared-page logic
runs. Do not "fix" it by editing the spec alone — check the project's own fixtures module (e.g.
`playwright/fixtures/fixtures.ts` — see home-app-structure imports) that specs pull `test`/`expect`
from:

| Likely cause in the fixtures file | Fix |
|-----|-----|
| A custom `page`/`context` fixture calls `browser.newContext()` (or `context.newPage()` off a fresh context) instead of reusing what Automate already opened | Rewrite the fixture to reuse the existing context — never open a second one |
| `test.use({ storageState: … })` or a `beforeAll` that opens `browser.newContext({ storageState })` for auth setup | On Automate, storage-state-via-new-context is not supported; log in through the shared page/UI instead, or seed cookies via `lambdatest.yml`/API — never a second context |
| SDK run without `--workers=1` — multiple workers each try to open a context inside the **same** TestMu session | Always run with `--workers=1` (per Mandatory order step 9); one worker = one session = one context |

Minimal reusing-fixture pattern (`search_files` the fixtures module for any `browser.newContext(`
match before every Automate run, and replace it with this shape):

```typescript
import { test as base, expect } from "@playwright/test";
import type { Page } from "@playwright/test";

export const test = base.extend<{ page: Page }>({
  // Reuse the context/page TestMu already provisioned — never browser.newContext() here.
  page: async ({ page }, use) => {
    await use(page);
  },
});
export { expect };
```

If the fixture must expose a POM or extra helper, extend this same `page` fixture (inject POMs
keyed off the reused `page`) rather than layering another `newContext()`/`newPage()` call on top.

### Avoid TIMEOUT / high user time / session idle

High % user time = **spec hung**, not BS infra. Use `waitUntil: "domcontentloaded"` only (never
`"load"` / `"networkidle"` on marketing / real mobile Safari). Fix locators; keep expect timeouts
≤10–15s. **Forbidden:** raise `test.setTimeout` as sole fix; long `waitForTimeout` (stops hub
commands → `Socket idle` / `TESTMU_IDLE_TIMEOUT`). Keep commands flowing with explicit
expects. Top-level `idleTimeout` is required in authored yml (TestMu max 300). When
`TESTMU_IDLE_TIMEOUT` is set, normalize injects that value if the key is missing.

### Below-the-fold / lazy-mounted asserts

Any element not in the initial viewport (footer, late sections, banners, chat widgets, carousels)
must be scrolled into view **before** a visibility assert:

```typescript
const footer = page.getByRole("contentinfo");
await footer.scrollIntoViewIfNeeded();
await expect(footer, "footer visible after scroll").toBeVisible();
```

Do **not** "fix" these races with `networkidle` or global timeout bumps. Intermittent-only
cloud fails where local triage shows the element → infra flake (reporting taxonomy).

## Tools

| Tool | Use |
|------|-----|
| `testmu_check_configuration` | First every session |
| `testmu_setupTestMuAutomateTests` | Web Playwright (`nodejs`) desktop + mobile — writes `lambdatest.yml` |
| `testmu_setupTestMuAppAutomateTests` | Native apps only (`appPath`; param is `project` not `projectName`) |
| `testmu_runAppTestsOnTestMu` | Espresso / XCUITest |
| `testmu_takeAppScreenshot` / `testmu_fetchAutomationScreenshots` | Live Appium shot / Automate session shots — auto-saved to disk and Slack |
| `testmu_getBuildId` / `listBuildId` / `listTestIds` | IDs |
| `testmu_fetchBuildInsights` / `fetchRCA` / `getFailureLogs` / `getSmartUIScreenshotInfo` | Debug |
| `testmu_fetchSelfHealedSelectors` / `prepareSelfHealingPlan` | Locator fixes (`autoHeal: true` in yml) |
| `testmu_runPercyScan` / `addPercySnapshotCommands` / `analyzeSmartUIRun` | Visual (SmartUI) |
| `testmu_startAccessibilityScan` / `getAccessibilityReport` | WCAG |

## Workflow (MCP snippets — execute Mandatory order)

**Authoring:**
```
testmu_setupTestMuAutomateTests
  projectName: your-org-layout
  project_path: <clone root>
  detectedLanguage: nodejs
  detectedBrowserAutomationFramework: playwright
  detectedTestingFramework: playwright
  devices: [{ "platform": "windows", "osVersion": "11", "browser": "chrome", "browserVersion": "latest" }]
```
```bash
# run_command: argv + env_vars={BASE_URL}; executor injects credentials
node_modules/.bin/playwright-node-sdk playwright test playwright/tests/layout/ --workers=1 --retries=0
```
Heal failing files on Windows Chrome — not real phone.

**Final mobile:** set `platforms` so `|platforms| ≤ parallelsPerPlatform` (default 1 → **one**
user device) → SDK run → repeat for remaining devices. MCP may write ≤2 devices; shrink to the
parallel cap before the SDK run. Expect multi-minute waits. **Before push:** merge into yml the
**full** user device list (uncapped) and confirm every requested device is present.

**Debug:** `fetchBuildInsights` → `listTestIds` → `fetchRCA` / logs / screenshots → heal on
Windows Chrome + viewport → final real-device re-run. Do not report success while final fails.

**App Automate (custom binary only):**
```
testmu_setupTestMuAppAutomateTests
  project: your-org-mobile-app
  appPath: path/to/app.apk   # or .ipa or lt://...
  detectedFramework: appium
  detectedLanguage: nodejs
  detectedTestingFramework: mocha
  devices: [{ "platform": "android", "deviceName": "Vivo Y22", "osVersion": "12" }]
  # iOS: devices: [{ "platform": "ios", "deviceName": "iPhone 17", "osVersion": "26" }]
```

Custom native App Automate needs a real `.apk`/`.ipa`/`bs://` as `appPath`. Never pass
`MOBILE_TOOL_*` ids as TestMu `appPath` — primary/secondary production app explore is `mobile-discovery`.
Default devices when the user does not name one: **Vivo Y22** `12` and **iPhone 17** `26`.

## Failure playbook (symptom → action)

| Symptom | Do |
|---------|----|
| Plan expired | Renew at https://accounts.lambdatest.com/
| `Could not find device` | Unquote scalars; set `isRealMobile: true`; catalog pair; ask user — do not switch product |
| yml missing a user-requested device at push | Patch `platforms` to the **full** matrix before `push_files` — parallel-capped yml is OK only while testing |
| Test-run yml has more platforms than `parallelsPerPlatform` | Shrink `platforms` to ≤ `parallelsPerPlatform` before SDK run — extras serialize and lengthen one build |
| iOS + `console`/`geoLocation`/`resolution`/`playwrightLogs` | Remove — unsupported; keep `network: false` |
| `Unsupported Playwright command` / `Only one browser tab` / axe on iOS | Platform limitation — gate/skip the API; never product bug; a11y via MCP scan or desktop/Android axe |
| Mass 404 / unreachable / login wall on one platform only | Check `BASE_URL` in SDK `env_vars` vs hunt starting page before filing |
| `Socket idle` / `TESTMU_IDLE_TIMEOUT` / `ABRUPT_CLOSE` / `ERR_CONNECTION_*` | One targeted re-run; ensure `idleTimeout: 300`; then soft-fail as cloud session / network flake if authoring baseline + local triage green |
| pip / python3 -m blocked | npm only |
| Local playwright as BS verdict | Stop; use Automate MCP |
| SDK exit 124/-15/timeout | Poll MCP build/RCA — not automatic cloud fail; one re-run if session-level |
| Exit 1 + only `npm notice` | MCP logs/RCA before re-run |
| Per-file `build` first pass | One directory SDK run |
| Mega-spec TIMEOUT | Split `verify-<page>-….spec.ts`; directory first pass; heal single file |
| Geolocation `{}` mismatch | Strip Playwright geo; never yml `geoLocation` as “fix” (never on iOS) |
| `Project(s) "webkit" not found` | Drop `--project` |
| Orphaned `browser-context@…` / `Only one browser context is allowed` | Check the imported **fixtures file** first (see § Custom fixtures creating an extra context) for `browser.newContext()` / `storageState` context / missing `--workers=1`; then one `test()` or serial shared page `async () =>`; bare `newContext` once |
| TIMEOUT / 75%+ user time | `domcontentloaded`; fix locators; one context; scroll before below-fold asserts — not timeout bumps |
| “No BrowserContext” throw | Empty `contexts()` is normal — create once |
| curl / bare cat logs | MCP / `read_text_file` |
| Creds in MCP args / `run_command` env / argv / `export` / `npx setup --key` | Stop probing or injecting; code-executor supplies credentials. Pass only `BASE_URL`. |
| Website→App Automate | Wrong — Web Automate |
| App on automation.lambdatest.com | Use app-automate + `appPath` |
| App MCP `projectName` | Use `project` |
| App `detectedLanguage: python` | Always `nodejs` |
| Specs under `/tmp/testmu-*` | Clone + `playwright/tests/` |
| Unclear BS failure | `browser_tool` at phone viewport → Windows Chrome heal → final real device |
| Closed after local `browser_tool` only | Must re-run TestMu MCP |

## PR gate (after TestMu)

When cloud finishes (pass or user stopped), ask before any GitHub write:

> TestMu finished for Playwright specs under `playwright/tests/…`. Create a PR on `<selected-owner/repo>`?

**Yes** → `github` skill: restore `lambdatest.yml` `platforms` to the **full** user-requested
device matrix → branch → push → PR. Strip `specs/`, reports, `log/`, `lambdatest.yml` secrets;
ensure `log/` is in `.gitignore`. Never push a single-device leftover from the last cloud run.
**No** → report only. “No mid-run confirmations” does **not** skip this ask. If cloud never
passed and user did not ask for WIP, prefer report-only (still offer PR for draft specs).

## Report

`post_file_to_slack`: pages/flows, per-device pass/fail, screenshots, failure logs, build/session
IDs. File bugs for confirmed regressions. Then PR gate.

Screenshots/images from `fetchAutomationScreenshots`, `takeAppScreenshot`, `getSmartUIScreenshotInfo`, or `fetchRCA` are
automatically saved under `BROWSER_MEDIA_PATH` and posted to the active Slack thread — do not
re-upload them yourself or paste base64 into chat. Just reference the reported `Saved to:` path
when citing evidence (e.g. in a filed bug or the final report).

## Example prompts

| User says | You do |
|-----------|--------|
| BS layout on your-app.com, iPhone 15 Pro Max, generate Playwright, no mid-run confirms | Follow **Mandatory order** (viewport `430×932`) → Windows Chrome heal → final iPhone → report → **ask PR** |
| Generate Playwright for home + TestMu | Clone → `playwright/tests/…` → Web Automate → report → ask PR |
| Website/layout + named phone | Web Automate — no IPA/APK |
| Custom native app + device | App Automate + real binary |

## Graceful degradation / security

Missing creds after `testmu_check_configuration` succeeds: report an executor configuration
fault and stop; do not probe or inject secrets. Plan expired: renew subscription. Never commit,
log, echo, or `npx setup --key` secrets. Never commit/push SDK `log/` (gitignore it). Never
login/signup on public-page marketing crawls.
