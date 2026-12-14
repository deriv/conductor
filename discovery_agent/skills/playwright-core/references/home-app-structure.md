# Home-app Playwright structure

Canonical Playwright layout for `{QUALITY_AUTOMATION_REPO}` (default
`your-org/quality-automation`). Match this document when generating or healing your-app.com web
specs. Write only into the GitHub clone used for PRs;
follow existing conventions, fixtures, and POM patterns in that clone.

## Directory map

```
playwright.config.ts          # root config (testDir → ./playwright/tests)
playwright/
  fixtures/
    fixtures.ts               # import { test, expect } from here (never @playwright/test)
  pages/                      # Page Objects (*Page.ts)
  tests/                      # Specs — mirror app routes (auth/, home/, account/, …)
  utils/                      # helpers + re-exports (e2e-tests-core when present)
  flows/                      # flow/catalog/coverage docs
  test-data/                  # upload assets (images/, files/)
  .env.staging / .env.production   # gitignored; loaded via TEST_ENV
```

Plan/manifest for agent runs (stripped before final PR):

- `specs/plan.md` — test plan (write with **absolute** clone path, e.g.
  `/workspace/exec/…/home-app/specs/plan.md` — relative `specs/plan.md` is denied)
- `specs/generated.txt` — list of newly written `.spec.ts` paths

## Naming and tags

| Kind | Rule |
|------|------|
| Spec file | `verify-<feature>-<scenario>.spec.ts` under `playwright/tests/<module>/` |
| Test title | Must start with `VERIFY …` |
| Tags | On `test.describe({ tag: [...] })` only — never on individual `test()` |
| Page object | `PascalCase` + `Page` suffix → `playwright/pages/<Name>Page.ts` |

Common tags: `@desktop`, `@mobile`, `@smoke`, `@staging`, `@production`, feature tags (`@auth`, `@home`, `@account`, …).

## Modular specs (required)

**One page or scenario per file.** Split so each `verify-*.spec.ts` is independently runnable
(especially under TestMu HyperExecute — smaller files avoid session `TIMEOUT`).

| Do | Don't |
|----|--------|
| `layout/verify-homepage-….spec.ts`, `layout/verify-settings-….spec.ts`, … | One `verify-your-org-public-layout.spec.ts` that visits every public URL |
| Shared header/footer/nav on a POM / util imported by specs | Duplicate or grow a mega-spec with shared `test()` crawling N pages |
| Name files after the page/flow under test | Catch-all names (`verify-all-pages`, `verify-public-layout`) |
| **Layout / Automate:** exactly **one** `test('VERIFY …')` per file with many expects | 5–7 serial `test()`s for header/hero/footer in one file |

Generator skill (`playwright-generator`) owns authoring. TestMu first pass runs the **module
directory once** (`playwright/tests/layout/ --workers=1 --retries=0`); re-run a single file only
when healing a failure.

## Imports and fixtures

```typescript
import { test, expect } from "../../fixtures/fixtures";
```

- Register every new page object on the fixture in `fixtures.ts`.
- Specs use fixture-injected pages (`loginPage`, `homePage`, …) — no inline `page.getByTestId` for app UI when a POM exists.
- Prefer existing POM methods (e.g. `loginPage.login(...)`) over re-implementing flows.

## Assertions

Always include a message:

```typescript
await expect(page, "URL should be /dashboard/home after login").toHaveURL(
  /\/dashboard\/home/,
);
```

After navigation or important actions, assert a **unique element on the new page** — URL-only or “element gone” checks are insufficient.

## Config / env

| Var | Role |
|-----|------|
| `TEST_ENV` | `staging` \| `production` → loads `playwright/.env.${TEST_ENV}` |
| `BASE_URL` | Overrides Playwright `baseURL` |
| `TEST_EMAIL` / `TEST_PASSWORD` | Default login (and other `TEST_*_EMAIL` scenario accounts) |

Root `playwright.config.ts`: `testDir: ./playwright/tests`, multi-project browsers (chromium, mobile, firefox, webkit). Run with `TEST_ENV=staging npx playwright test …` (or `run_playwright_script` for local agent runs).

**Do not** create `playwright/.env.*` or root `.env` via `write_file` / `touch` / shell redirect —
file tools block those paths. After `clone_repository`, CI-oriented `.env` files (including
`playwright/.env.staging` and `.env.production` when `playwright/` exists) are already provisioned.

Import fixtures: `import { test, expect } from "../../fixtures/fixtures"` — never bare
`@playwright/test` for home-app specs.

## TestMu

For cloud runs, load **`testmu-testing`** and follow that skill (clone workspace,
mobile-web author/heal on TestMu Windows Chrome + phone CSS viewport then real-device final
pass with `isRealMobile: true`, geolocation strip, single BrowserContext, MCP run/debug, PR gate).
Author under this same `playwright/tests/` tree in the cloned home-app — do not greenfield under
`/tmp/testmu-*`. Keep Automate-targeted files modular (see § Modular specs).
