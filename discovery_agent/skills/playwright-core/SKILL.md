---
name: playwright-core
description: Battle-tested Playwright patterns for E2E, API, component, visual, accessibility, and security testing. Covers locators, assertions, fixtures, network mocking, auth flows, debugging, and framework recipes for React, Next.js, Vue, and Angular. TypeScript and JavaScript.
---

# Playwright Core Testing

> Opinionated, production-tested Playwright guidance — every pattern includes when (and when *not*) to use it.

**46 reference guides** covering the full Playwright testing surface: selectors, assertions, fixtures, network mocking, auth, visual regression, accessibility, API testing, debugging, and more — with TypeScript and JavaScript examples throughout. **All code samples in these guides are illustrative only;** adapt patterns to your scenario and app to avoid overfitting.

## Golden Rules

1. **`getByRole()` over CSS/XPath** — resilient to markup changes, mirrors how users see the page
2. **Never `page.waitForTimeout()`** — use `expect(locator).toBeVisible()` or `page.waitForURL()`
3. **Web-first assertions** — `expect(locator)` auto-retries; `expect(await locator.textContent())` does not
4. **Isolate every test** — no shared state, no execution-order dependencies
5. **`baseURL` in config** — zero hardcoded URLs in tests
6. **Retries: `2` in CI, `0` locally** — surface flakiness where it matters
7. **Traces: `'on-first-retry'`** — rich debugging artifacts without CI slowdown
8. **Fixtures over globals** — share state via `test.extend()`, not module-level variables
9. **One behavior per test** — multiple related `expect()` calls are fine
10. **Mock external services only** — never mock your own app; mock third-party APIs, order services, email
11. **Pin `@playwright/test` to exact `1.61.0`** — TestMu's server env is not compatible with 1.62.x yet. No `^`/`~` ranges, no `@latest`, no `1.62.x`. In `package.json`: `"@playwright/test": "1.61.0"`. Install with `npm install --save-exact @playwright/test@1.61.0`.

## Target repos

| Product surface | Repository |
|-----------------|------------|
| **your-app.com web** (public pages and the signed-in app) | `{QUALITY_AUTOMATION_REPO}` |
| **Your Org native mobile app** | `{MOBILE_APP_REPO}` |

When generating or healing specs for `{QUALITY_AUTOMATION_REPO}`, follow
[home-app-structure.md](references/home-app-structure.md) (directory map, fixtures import,
`verify-*` naming, **modular specs** — one page/scenario per file, tags, `playwright/tests/`).
Load `quality-automation-knowledge` and read `knowledge/` for journeys, usability checks, and
selectors. For `{MOBILE_APP_REPO}`, match that clone's Playwright layout. Write only into
the selected GitHub clone.

Cloud execution: load `testmu-testing` and run via `testmu_*` MCP from the
clone — modular folder once (`layout/ --workers=1 --retries=0`); single-file path only when
healing. Do not treat `/tmp/testmu-*` as the default workspace.

**Cloudflare Turnstile:** when configuring Playwright or blocked by Turnstile / Cloudflare bot
checks, load `playwright-cloudflare-turnstile` and set the org-marked Desktop Chrome
`userAgent` in `playwright.config.ts` (see that skill — do not invent a custom UA).

## Guide Index

### Writing Tests

| What you're doing | Guide | Deep dive |
|---|---|---|
| Home-app repo layout & conventions | [home-app-structure.md](references/home-app-structure.md) | |
| Choosing selectors | [locators.md](references/locators.md) | [locator-strategy.md](references/locator-strategy.md) |
| Assertions & waiting | [assertions-and-waiting.md](references/assertions-and-waiting.md) | |
| Organizing test suites | [test-organization.md](references/test-organization.md) | [test-architecture.md](references/test-architecture.md) |
| Playwright config | [configuration.md](references/configuration.md) | Cloudflare Turnstile → load `playwright-cloudflare-turnstile` |
| Fixtures & hooks | [fixtures-and-hooks.md](references/fixtures-and-hooks.md) | |
| Test data | [test-data-management.md](references/test-data-management.md) | |
| Auth & login | [authentication.md](references/authentication.md) | [auth-flows.md](references/auth-flows.md) |
| API testing (REST/GraphQL) | [api-testing.md](references/api-testing.md) | |
| Visual regression | [visual-regression.md](references/visual-regression.md) | |
| Accessibility | [accessibility.md](references/accessibility.md) | |
| Mobile & responsive | [mobile-and-responsive.md](references/mobile-and-responsive.md) | |
| Component testing | [component-testing.md](references/component-testing.md) | |
| Network mocking | [network-mocking.md](references/network-mocking.md) | [when-to-mock.md](references/when-to-mock.md) |
| Forms & validation | [forms-and-validation.md](references/forms-and-validation.md) | |
| File uploads/downloads | [file-operations.md](references/file-operations.md) | [file-upload-download.md](references/file-upload-download.md) |
| Error & edge cases | [error-and-edge-cases.md](references/error-and-edge-cases.md) | |
| CRUD flows | [crud-testing.md](references/crud-testing.md) | |
| Drag and drop | [drag-and-drop.md](references/drag-and-drop.md) | |
| Search & filter UI | [search-and-filter.md](references/search-and-filter.md) | |

### Debugging & Fixing

| Problem | Guide |
|---|---|
| General debugging workflow | [debugging.md](references/debugging.md) |
| Specific error message | [error-index.md](references/error-index.md) |
| Flaky / intermittent tests | [flaky-tests.md](references/flaky-tests.md) |
| Common beginner mistakes | [common-pitfalls.md](references/common-pitfalls.md) |

### Framework Recipes

| Framework | Guide |
|---|---|
| Next.js (App Router + Pages Router) | [nextjs.md](references/nextjs.md) |
| React (CRA, Vite) | [react.md](references/react.md) |
| Vue 3 / Nuxt | [vue.md](references/vue.md) |
| Angular | [angular.md](references/angular.md) |

### Specialized Topics

| Topic | Guide |
|---|---|
| Multi-user & collaboration | [multi-user-and-collaboration.md](references/multi-user-and-collaboration.md) |
| WebSockets & real-time | [websockets-and-realtime.md](references/websockets-and-realtime.md) |
| Browser APIs (geo, clipboard, permissions) | [browser-apis.md](references/browser-apis.md) |
| iframes & Shadow DOM | [iframes-and-shadow-dom.md](references/iframes-and-shadow-dom.md) |
| Canvas & WebGL | [canvas-and-webgl.md](references/canvas-and-webgl.md) |
| Service workers & PWA | [service-workers-and-pwa.md](references/service-workers-and-pwa.md) |
| Electron apps | [electron-testing.md](references/electron-testing.md) |
| Browser extensions | [browser-extensions.md](references/browser-extensions.md) |
| Security testing | [security-testing.md](references/security-testing.md) |
| Performance & benchmarks | [performance-testing.md](references/performance-testing.md) |
| i18n & localization | [i18n-and-localization.md](references/i18n-and-localization.md) |
| Multi-tab & popups | [multi-context-and-popups.md](references/multi-context-and-popups.md) |
| Clock & time mocking | [clock-and-time-mocking.md](references/clock-and-time-mocking.md) |
| Third-party integrations | [third-party-integrations.md](references/third-party-integrations.md) |

### Architecture Decisions

| Question | Guide |
|---|---|
| Which locator strategy? | [locator-strategy.md](references/locator-strategy.md) |
| E2E vs component vs API? | [test-architecture.md](references/test-architecture.md) |
| Mock vs real services? | [when-to-mock.md](references/when-to-mock.md) |
