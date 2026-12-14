---
name: mobile-discovery
description: >-
  How to behave when exploring a native mobile app on a TestMu real
  device via `mobile_tool`. Load BEFORE the first `mobile_tool` action. Drives a
  persistent Appium session (observe → act → verify loop) as the discovery step
  before Appium specs. Not for website-on-phone (use `web-discovery`).
  Triggers: native app, tap/swipe on real device, TestMu Appium discovery,
  `mobile_tool`.
---

# Mobile Discovery — TestMu real device via `mobile_tool`

This skill governs interactive native-app exploration on a TestMu real
device. Drive **only** with **`mobile_tool`**. Pass **flat** fields (`action`,
`platform`, `using`, `value`) — never wrap them in an `args` object. Prefer
`accessibility id` (`using` may be omitted). **Never put `"` inside `value`**.
If you must use xpath, use **single quotes only**: `//*[@name='Log in']` (iOS) or
`//*[@content-desc='Log in']` (Android).

**Do not** use `run_command`, curl, `python -c`, or a workspace Python helper for hub
HTTP. Session id is stored after `start`.

| Use this skill for | Use a different skill instead |
|--------------------|-------------------------------|
| Explore the primary or secondary app on a real device, observe screens, tap flows | Writing/running Appium test suites |
| Locating selectors and screen structure before authoring | Website layout on phone → `web-discovery` |
| Verifying a mobile analytics finding live on device | Product-analytics-only questions → product_analyst_agent |

**This skill is the primary path** (`mobile_tool` on TestMu).

**Skill gate (visual / UX / hunt):** Before the first audited screen of a UI/UX, usability,
accessibility, visual, design, explore, discovery, journey, or bug-hunt task, load
`mobile-usability-audit` and `ui-standards-audit` (then focused `ui-*` sub-skills as
needed). Say which skills you loaded. Do not review visuals from general knowledge alone.

If the cloud session remains **blocked** after one retry, report failure. Report
**iOS as untested** when no iOS session completed. If Android already completed
and only iOS is blocked, keep the Android result.

TestMu sessions die when idle — see Keep-alive below.

---

## Observe → act → verify (mandatory loop)

On **every** new screen and **before/after** each meaningful action:

1. **Capture** — `mobile_tool` `action=look`. XML **plus** a screenshot you can see
   (image is injected on the next turn via Artifact ID / Filename). `source` is XML-only.
   Android: `content-desc` / `text` / `resource-id` / `bounds` `[x1,y1][x2,y2]`.
   iOS: `name` / `label` / `value` / `x,y,width,height` (logical points, not screenshot pixels).
2. **Read** — locators from XML; visual state (enabled, clipped, overlay) from the screenshot.
3. **Act** — `tap` / `type` / `swipe` (locator-first).
4. **Verify** — a **fresh** `look`. Extra `screenshot` with `post_to_slack=true` only when
   the human needs the image in Slack, or you need a Saved-to path for GitHub.
   On iOS, page source can lag the screenshot after a swipe — screenshot is ground truth.

Do **not** act from stale source. Re-look after navigation, dialogs, and failed finds.

HTTP 200 / click success is **not** evidence the UI changed. Screenshot + fresh source are.

### Snapshot escalation when source is sparse

React Native / Flutter apps often return sparse element trees:

1. `look` — parse `content-desc` + `text`, and **look at the injected screenshot**
2. Include container / layout nodes (do **not** skip ViewGroups)
3. If XML is too sparse, trust the screenshot from that same `look`
4. Coordinates last resort after documenting why locator failed

---

## Prerequisites

- **`mobile_tool`** on the ADK server. TestMu credentials come from settings — never pass
  the access key as a tool argument, never log it.
- App custom_id is resolved automatically from settings (see Session setup below). Never pass an `lt://APP…` URL.
- Default device table (use when user does not name a device):

| Platform | deviceName | osVersion |
|----------|------------|-----------|
| Android | Vivo Y22 | `12` |
| iOS | iPhone 17 | `26` |

If a device is unavailable, substitute the nearest available catalog device and note the substitution.

Missing app or device → **fail fast**. Do not invent app IDs or device names.

**App + project (mandatory):** this skill drives whichever native app the caller requests. Use the matching custom_id, `project`, and GitHub product label — do not invent names outside this table:

| App | Android custom_id | iOS custom_id | `project` | product label |
|-----|-------------------|---------------|-----------|---------------|
| `com.your-org.app` | `{MOBILE_TOOL_ANDROID_APP}` | `{MOBILE_TOOL_IOS_APP}` | `your-org-mobile-app` | `product:native-mobile-app` |
| `com.your-org.secondary` | `{MOBILE_TOOL_SECONDARY_ANDROID_APP}` | `{MOBILE_TOOL_SECONDARY_IOS_APP}` | `your-org-secondary-app` | `product:secondary-mobile-app` |

Run **both** default devices unless the prompt names a device or narrows to one platform. One platform per session, then the other. Omit `device_name` / `os_version` / `project_name` / `build_name` unless the user names a device — the tool applies this table. Optional `session_name` is a short job label only.

**Primary app (`com.your-org.app`):** load any installed product journey skill(s) as needed. Default safety: no live orders, no document uploads, and no irreversible security changes.

**Secondary app (`com.your-org.secondary`):** load any installed product journey skill(s) as needed. Credentials via `credentials` (`secondary_client_*` / `secondary_initiator_*`) — no self-signup. Two-party flows stay on one session (log out / log in as the other role). Finish or close anything you created before `end`. Upload-fixture media attaches on `start` (below).

---

## Session setup

### start (mandatory)

`mobile_tool` `action=start` with `platform` (`android` | `ios`) and `app`
(`com.your-org.app` | `com.your-org.secondary`, aliases `your-app` / `your-secondary`).

The tool resolves `GET /app/custom_id/{custom_id}` internally, starts with
`desiredCapabilities` (180s start timeout, `newCommandTimeout` / `idleTimeout` 300s).
TestMu auto-detects `automationName` (`uiautomator2` / `XCUITest`) — do not pass it.
Android also sets `unicodeKeyboard` + `resetKeyboard`. iOS does **not** (the OS keyboard
will show when a field is focused). **Never hardcode an `lt://APP…` URL.** If no uploaded
app matches → fail fast. Log the resolved `lt://APP…` from the tool result (safe; not a secret).

Optional: `device_name`, `os_version`, `project_name`, `build_name`, `session_name`,
`media_ids` (list of extra `lt://MEDIA…`, max 5), `geo_location` (ISO2 country code
at start — TestMu `geoLocation` cap). Cron jobs omit device/app/project/build and
use these defaults. `build` is `<project>-<platform>-<deviceName>`.

For **`com.your-org.secondary`**, start also resolves `{MOBILE_TOOL_SECONDARY_UPLOAD_VALID}` and
`{MOBILE_TOOL_SECONDARY_UPLOAD_INVALID}` via `mfs/v1.0/media/list?custom_id=` and sets
`uploadMedia` to `lt://MEDIA…` (PDF → Documents, JPG → gallery). **Never hardcode a
`lt://MEDIA…` hash.** There is **no hub tool to upload media** — ops re-uploads with the
same custom_id. If a journey needs an upload fixture and the picker does not show it,
fail fast.

### Keep-alive / idle

TestMu idle-kills after **300s** with no hub traffic (`newCommandTimeout` /
`idleTimeout` are both 300s).

**Do not** background-ping. One-shot `action=alive` only when you are about to act. If a command
returns **session_dead** (404), start a new one. Gaps longer than **300s**: `end` and start
fresh (or accept idle death). Device allocation can take **~60–180s**.

**Always `action=end` on both success and failure.** One session at a time.

### Project / build / session (mandatory)

`start` sets these from the App + project table. Omit unless the user names a value (`session_name` may be a short job label):

| Field | Default | Notes |
|-------|---------|--------|
| `project` | **`your-org-mobile-app`** (`com.your-org.app`) or **`your-org-secondary-app`** (`com.your-org.secondary`) | Dashboard grouping. |
| `build` | `<project>-<platform>-<deviceName>` | e.g. `your-org-mobile-app-android-Vivo Y22`. |
| `name` | Short task label (`session_name`) | e.g. `mobile-bughunt`, `signup`, `secondary-sell-journey`. |

**Soft keyboard:**
- **Android:** start sets unicode IME — the OS keyboard usually stays hidden. Confirm with `screenshot` before treating coverage as a blocker.
- **iOS:** the OS keyboard **does** appear after `type`. Dismiss by tapping outside the field (e.g. a login screen's dismiss-keyboard gesture area). There is no `key` action.

---

## Tapping (locator-first — mandatory)

**Always tap by locator, never lead with coordinates.** Coordinates are last resort only
after full escalation fails.

`mobile_tool` `action=tap` with `value` (**accessibility id** by default — omit `using`).
Do **not** put `"` inside any string argument.

| Strategy | `using` | `value` example (JSON-safe) |
|----------|---------|-----------------------------|
| accessibility id / content-desc / name | omit or `accessibility id` | `Log in` |
| xpath | `xpath` | Android: `//*[@content-desc='Log in']`. iOS: `//*[@name='Log in']` |
| Android UiSelector | `-android uiautomator` | Prefer accessibility id. UiSelector is Java — needs `"` in the selector; in JSON escape them: `new UiSelector().text(\"Create account\")` |
| iOS predicate | `-ios predicate string` | `type == 'XCUIElementTypeTextField'` or `name == 'Log in'` |
| iOS class chain | `-ios class chain` | `**/XCUIElementTypeButton[\`name == 'Back'\`]` |

| Platform | Prefer | Locator examples |
|----------|--------|------------------|
| **Android** | find + click (tool does this) | `accessibility id` first; xpath with `'…'`; uiautomator only if needed (escape `\"` in JSON) |
| **iOS** | find + click | `accessibility id` (`name`/`label`, e.g. `Log in`, `Email`). Predicate and class chain both work on TestMu XCUITest. |

If iOS click is **silently ignored**, `tap` with `x`,`y` at the element's **bounds center**
(from source XML) — screenshot coords only last resort.

### Deriving a locator from `look`

Priority order for picking the best stable locator:
1. Accessibility / semantic label (`description` / `content-desc` / `name` / `label`) — preferred (often `page_element_label`)
2. Visible `text` / `label` (button title, link copy)
3. `text`/`description` + `class` / element type when label alone is ambiguous
4. Same as (3) + `.instance(N)` / tightened XPath (duplicates)

Ignore `bounds` / `rect` / `x,y` for tapping — layout only (except iOS ignored-click fallback).

**Field → locator cheat sheet:**

| Element field | Android locator | iOS locator |
|---------------|-----------------|-------------|
| `text` / label | `.text("Continue")` | `accessibility id` `Continue` or `label == "Continue"` |
| `content-desc` / description | `.description("login_page_button_login")` | `accessibility id` `login_page_button_login` |
| Ambiguous (several matches) | add `.className("…")` and/or `.instance(N)` | tighten XPath / predicate |
| No text and no description | escalate source → coords as last resort | same |

### Coordinates: last resort only

Use `tap` `x`,`y` **only if all of these are true:**
1. Snapshot escalation completed (all steps above)
2. No usable text / description / accessibility id / name for the control
3. You documented why the locator path failed

Do not jump to coordinates after a single failed locator.

---

## Typing

- **Android:** start already sets unicode IME — do not invent a “keyboard covering” blocker unless a screenshot shows the soft keyboard.
- **iOS:** the OS keyboard **will** show after focusing a field. That is expected. Dismiss by tapping outside (e.g. the login screen's dismiss-keyboard gesture area).
- **Email and ordinary editable form fields:** use `action=replace` with
  `using` + `value` plus `text`. It replaces prior content rather than appending.
  Follow immediately with `action=look`; verify the visible email/text exactly,
  before submitting.
- **Stored passwords:** use `action=replace` with `using` + `value` plus
  `credential_key` (for example `test_client_password`) and omit `text`.
  Follow immediately with `action=look`; verify only that the password is masked
  and non-empty. Never report or expose the value.
- **OTP/PIN or intentional append:** use `action=type` with `using` + `value`
  plus `text`. Confirm focus first. Android uses true key injection via
  `mobile: type` so OTP/PIN boxes paint; it does not replace existing content.
  iOS retains clear + setValue behaviour.
- **Android OTP fallback:** if `type` leaves PIN boxes empty on screenshot, tap/focus the field then `action=keycode` with digit `text` (or one `keycode` like `DEL` / `ENTER` / `67`). Do not use keycode as the first try.
- Never type blind — type injections go nowhere when nothing is focused and still report success.
- **OTP / PIN (Android):** Prefer `type` into the single OTP `EditText` (covers the whole row). Confirm with **`screenshot` / `look`** — a11y `text` length can lie. Do not echo OTP digits in captions (use “OTP entered”).
- **iOS `element/text` is not proof of typing.** GET text often returns the accessibility **name** (e.g. `Email`) even after a successful type. Confirm with `screenshot`.

### Search fields / dynamic filter

Many search bars filter on `onInput` / `onChanged`. Automation typing often does **not** fire that event.

1. Enter the query (`type`).
2. If the query is in the field but the list did not filter — **this is not an app bug.** Do not file a GitHub issue or note it as a finding.
3. **Fallback:** scroll / `scrollIntoView` to the row by visible text/label (`swipe`, or `-android uiautomator` scrollIntoView then `tap`).

---

## Scrolling

- **Native Flutter/RN lists (default):** `action=swipe` with `x1,y1,x2,y2` (duration ~400ms). After swipe, re-look.
- **Android scroll-into-view:** `-android uiautomator` `new UiScrollable(new UiSelector().scrollable(true)).scrollIntoView(new UiSelector().descriptionContains("…"))` then tap.
- After any swipe/scroll: re-`look` before the next act.
- **Before concluding an element is absent, scroll in all plausible directions** — not just one swipe in the first direction tried.

---

## Mobile Testing Mindset

`mobile_tool` puts you in the position of a real phone user, not an automation script with privileged access. Beyond the specific screen in front of you, keep these mobile-specific factors in mind whenever they're relevant to the task:

- **Touch targets** — small or closely-packed controls are a real usability concern; if a tap consistently lands on the wrong neighboring element, that is itself worth noting, not just a coordinate-picking problem.
- **Gestures** — this toolset supports tap, swipe, and Android `keycode` (hardware keyevents). There is no pinch-to-zoom, rotate, or multi-touch gesture — do not claim to have tested those; note them as untested if the task calls for them.
- **On-screen keyboard interference** — with Android unicode IME (see Session setup), the soft keyboard usually stays hidden during automation typing. Only treat keyboard coverage as a blocker when a screenshot shows it covering a control; then dismiss by tapping outside the field.
- **Permission and system dialogs** — treat these like any other popup: read them, act on them as a real user would, and note in your report whether the app requested them at an expected point in the flow.
- **Interruptions** — `action=activate` (or tap the app icon on the launcher) back into the same package simulates resuming. There is no hardware Home key.
- **Deep links** — when relevant, open the app via start, or `activate` (`app_id` on Android / `bundle_id` on iOS). If activate fails, tap the launcher icon. Verify with `look` + `screenshot`. Never invent in-app URLs.
- **Uploaded app under test** — TestMu uses the uploaded production custom ids from the App + project table (`{MOBILE_TOOL_ANDROID_APP}` / `{MOBILE_TOOL_IOS_APP}` for `com.your-org.app`; `{MOBILE_TOOL_SECONDARY_ANDROID_APP}` / `{MOBILE_TOOL_SECONDARY_IOS_APP}` for `com.your-org.secondary`) resolved via `start` (never hardcode `lt://APP…`). You do **not** sideload or uninstall apps on the cloud device unless the task explicitly requires that and an operator has prepared it. For mobile-app GitHub work (clone / push / PR), use `{MOBILE_APP_REPO}` for `com.your-org.app` and `{SECONDARY_APP_REPO}` for `com.your-org.secondary`.
- **Geo-restricted testing** — pass `geo_location` (ISO2, e.g. `JM`, `ZA`) on `start`. TestMu `geoLocation` is a country/region code, not lat/long.
- **TestMu session** — one interactive session at a time via `mobile_tool`. Always `end` when done (success or failure). Use `project` / `build` from the App + project table. Do not background-ping; idle death after **300s** with the caps above is expected.

## Exploration Order

When asked to explore an app broadly rather than perform one specific task, work breadth-first in this order so the most business-critical surfaces are covered even if you run out of time or hit a blocker later on:

1. **First Launch** — splash screen, onboarding, permission prompts, sign-up/login entry points.
2. **Onboarding** — sign-up → verification → profile setup, if applicable.
3. **Core Flows** — the primary features the app exists for; main navigation, tabs, key screens.
4. **Edge Conditions** — backgrounding/foregrounding (`activate`, or tap the app icon), returning to a screen after navigating away, re-entering partially completed forms.
5. **Dependencies** — note what unlocks what (e.g. a feature only appears after completing a prior step) so gaps are explained in context rather than reported as isolated bugs.

**Intentional UX states are not blockers.** Plan gates, profile-completion prompts, and regional feature limits are often deliberate product behavior, not bugs. When you hit one, observe what the app actually shows, document it in your report, and continue exploring whatever remains reachable — do not treat it as a stuck step per the rule below unless the screen itself is broken (e.g. blank, crashed, or unresponsive).

---

## QA perception rules (applies to all platforms)

- **Never act on an element you have not actually seen.** Only tap / type into something present in the most recent `look` (XML + screenshot). Re-look if your last observation is more than one action old.
- **Never tap an element that appears visually disabled.** The `look` screenshot is ground truth for enabled/disabled.
- **Never ignore a popup, dialog, toast, or modal.** Read it, act on it as a real user would, then continue.
- **Screenshot + fresh source are the only source of truth for "did that work."** Tool success is not evidence; the next `look` / `screenshot` showing the expected state is.
- **When reporting or filing a bug, describe only what was visible** — the same standard a human tester's bug report would meet.

---

## Screenshots / evidence

`look` already captures a screenshot for **your** vision. Use `action=screenshot` when you
need a Slack upload or a `Saved to:` path for GitHub. Do **not** fetch `/screenshot` via
`run_command` (base64 stays on the executor; Slack/GitHub/vision cannot see it). Do **not**
use a different screenshot tool that starts/attaches another Appium session.

1. `look` — XML + screenshot injected for you. Primary observe/verify action.
2. `screenshot` — persists a compressed image under `{BROWSER_MEDIA_PATH}/hub/` and returns
   `Saved to:` + `Artifact ID` (no base64). Pass that absolute path to
   `create_github_issue(screenshot_paths=...)`. Optional `post_to_slack=true` uploads to Slack.
3. Off-screen content: scroll/swipe → `look` again before judging the screen.
4. Before filing a bug, take `screenshot` with `post_to_slack=true` (or use the Saved-to path).

---

## Geolocation

Set country on **start** with `geo_location` (TestMu `geoLocation` capability —
[IP Geolocation docs](https://www.testmuai.com/support/docs/appium-ip-geolocation/)).
ISO2 code only (e.g. `JM`, `ZA`, `MY`). Regions like `US/NYC` are also valid.
There is no mid-session change and no read-back API.

| Country | `geo_location` |
|---------|----------------|
| Jamaica | `JM` |
| South Africa | `ZA` |
| Malaysia | `MY` |
| Nigeria | `NG` |
| Kenya | `KE` |
| Indonesia | `ID` |
| Brazil | `BR` |
| United Kingdom | `GB` |
| Australia | `AU` |

---

## Stuck-step rule

If the same tap target has failed 3 times, stop rather than retrying a 4th time. Do **not** silently loop or guess new locators past 3 failures.

**Interactive session** (a human is present): ask

> "I've tried [describe what you attempted] 3 times without success.
> Last observed: [describe visible screen state].
> Could you clarify whether this step is expected to be reachable, or if there is a prerequisite I missed?"

**Autonomous / cron** (session ID starts with `cron:`, or the task says do not ask for confirmation): do **not** wait for a human. Report the stuck step + last screen, then follow the caller prompt (continue remaining coverage, STOP, or trigger the next job).

---

## Error handling

- **Session fails to start / app not found:** credentials or custom_id. Fail fast — do not invent an `lt://APP…` URL. Start uses a 180s HTTP timeout.
- **`look` persistently empty after full escalation:** the screen may use custom rendering (Flutter canvas). Use `screenshot` for visual state and coordinates as last resort.
- **`end` errors:** log and continue — session cleanup failure should not hide the real finding.
- `screenshot` then `end`, report step + app id + device, never keys.

Always include the TestMu session ID (from `start`) in any bug report or run summary.
Always close the session on success and failure.

---

## `mobile_tool` actions

| Intent | `action` | Args |
|--------|----------|------|
| start session | `start` | `platform`, `app`. Secondary app auto-attaches upload-fixture custom_ids. Optional device/project/session/`media_ids`/`geo_location` |
| liveness | `alive` | one-shot — **do not loop** |
| page source | `look` or `source` | XML. Android: `content-desc`/`bounds`. iOS: `name`/`label`/`x,y,width,height` |
| find | `find` | `using` + `value` |
| tap | `tap` | `using` + `value` (preferred) or last-resort `x`,`y` |
| replace field content | `replace` | `using` + `value` + `text`; then `look` before submit |
| type OTP/PIN or append | `type` | `using` + `value` + `text` |
| swipe | `swipe` | `x1,y1,x2,y2` (optional `duration_ms`, default 400) |
| screenshot | `screenshot` | optional `post_to_slack` (boolean, default false) |
| foreground app | `activate` | `app_id` (Android) / `bundle_id` (iOS); defaults to the started package |
| close | `end` | always — on success and failure |

Typical loop: `start` → `look` → `tap`/`replace`/`type`/`swipe` → `look` + `screenshot` → `end`.

---

## Bug reporting for native mobile

When filing a bug per the main bug-reporting workflow:

- Include the TestMu session ID, device name, OS version, and platform (`android` / `ios`).
- Numbered repro steps as `mobile_tool` actions as performed.
- Screenshot paths from `screenshot` `Saved to:` lines — pass those absolute paths in `screenshot_paths` on `create_github_issue` and in `slack_send_message(file_paths=...)`.
- Expected vs actual behaviour described in terms of **what was visibly rendered** — no inferred app internals.
- Apply the product label for the app under test (App + project table) in addition to `bug`: `product:native-mobile-app` for `com.your-org.app`, `product:secondary-mobile-app` for `com.your-org.secondary`.

State a priority (`P1-Urgent` / `P2-High` / `P3-Normal` / `P4-Low`) using the scale from Section 5
of the core prompt.
