# Playwright Best Practices

A concise, non-redundant reference for writing high-quality end-to-end tests.

**About code samples:** All code blocks in this document are **illustrative examples only**. Adapt patterns, selectors, and structure to your actual application and context — do not copy them literally; use them to understand the intended approach.

---

## Table of Contents

1. [Project Architecture](#1-project-architecture)
2. [Locator Strategy](#2-locator-strategy)
3. [Page Object Model](#3-page-object-model)
4. [Cross-Domain Page Objects](#4-cross-domain-page-objects)
5. [Fixtures](#5-fixtures)
6. [Waiting & Timing](#6-waiting--timing)
7. [Assertions](#7-assertions)
8. [Test Structure & Naming](#8-test-structure--naming)
9. [Credential & Data Security](#9-credential--data-security)
10. [Test Data Management](#10-test-data-management)
11. [Email & OTP Verification](#11-email--otp-verification)
12. [Feature Flags](#12-feature-flags)
13. [File Uploads](#13-file-uploads)
14. [Debugging](#14-debugging)
15. [Performance & Parallelism](#15-performance--parallelism)
16. [Cross-Browser & Mobile](#16-cross-browser--mobile)
17. [CI/CD Integration](#17-cicd-integration)
18. [Anti-Patterns](#18-anti-patterns)

---

## 1. Project Architecture

### Folder Responsibilities

For `{QUALITY_AUTOMATION_REPO}` / Your app E2E, these live under the `playwright/` prefix
(`playwright/pages`, `playwright/tests`, …) with root `playwright.config.ts`. See discovery
skill `playwright-core/references/home-app-structure.md`.

| Folder | Responsibility |
|---|---|
| `playwright/pages/` (or `pages/`) | Page Object Models — encapsulate selectors and user actions |
| `playwright/tests/` (or `tests/`) | Test specifications — business logic and assertions only (`verify-*.spec.ts`) |
| `playwright/fixtures/` (or `fixtures/`) | Custom fixtures — reusable setup, teardown, shared page objects |
| `playwright/utils/` (or `utils/`) | Pure helper functions — data generation, API wrappers, email utilities |
| `playwright/test-data/` (or `test-data/`) | Static files for upload tests — generic, non-PII sample documents and images |
| `playwright/test-results/` (or `test-results/`) | Generated output — screenshots, traces, videos, HTML reports |

### Dependency Flow

```
Tests → Fixtures → Pages → Utils
```

- **Tests** never import selectors directly; they use page objects.
- **Pages** never assert; they expose actions and state.
- **Utils** are pure functions with no Playwright dependencies where possible.
- **Fixtures** wire everything together and manage lifecycle.

### Separation Principles

- One page object per distinct page or domain.
- One test file per feature area.
- Utility functions must be used in two or more places before extraction.
- No speculative or "just in case" code.

---

## 2. Locator Strategy

### Priority Order

| Priority | Strategy | When to Use |
|---|---|---|
| 1 | `data-testid` | Always preferred — explicit, stable, decoupled from UI |
| 2 | `getByRole()` | Semantic elements (buttons, headings, links) |
| 3 | `getByLabel()` | Form fields with associated labels |
| 4 | `getByPlaceholder()` | Inputs with placeholder text |
| 5 | `getByText()` | Visible static content |
| 6 | CSS / XPath | Last resort only |

### Fallback Chains

Build resilient locators by chaining strategies with `.or()`:

```typescript
get emailInput(): Locator {
  return this.page.getByTestId('email-input')
    .or(this.page.getByRole('textbox', { name: /email/i }))
    .or(this.page.getByPlaceholder(/email/i))
    .or(this.page.getByLabel(/email/i))
    .or(this.page.locator('input[type="email"]'))
    .first();
}
```

### Forbidden Selectors

| Selector Type | Why It Breaks |
|---|---|
| `[style*="color:"]` | Changes with themes, dark mode, CSS refactors |
| `[style*="font-weight:"]` | Browser normalisation differences |
| `#app > div:nth-child(2) > input` | Any DOM restructure invalidates it |

Replace style selectors with `getByText()`, `getByRole()`, or `data-testid`.

---

## 3. Page Object Model

### Structure Template

```typescript
import { Page, Locator } from '@playwright/test';

export class ExamplePage {
  readonly page: Page;

  constructor(page: Page) {
    this.page = page;
  }

  // --- LOCATORS (getters with fallback chains) ---

  get submitButton(): Locator {
    return this.page.getByRole('button', { name: /submit/i });
  }

  // --- NAVIGATION ---

  async goto(): Promise<void> {
    await this.page.goto('/example');
    await this.page.waitForLoadState('domcontentloaded');
  }

  // --- INTERACTIONS (single-responsibility methods) ---

  async fillForm(data: FormData): Promise<void> {
    await this.nameInput.fill(data.name);
    await this.emailInput.fill(data.email);
  }

  // --- VERIFICATIONS (return booleans or values, don't assert) ---

  async getErrorMessage(): Promise<string | null> {
    if (await this.errorMessage.isVisible({ timeout: 2000 })) {
      return await this.errorMessage.textContent();
    }
    return null;
  }
}
```

### Rules

- Use **getter methods** for locators, not static properties — ensures fresh evaluation.
- Keep methods **single-responsibility**: `enterEmail()`, `clickSubmit()`, not `doEverything()`.
- Page objects **expose actions**, not implementation details.
- **Never put assertions** inside page objects — that belongs in tests.
- Prefix boolean methods with `is` or `has`; prefix retrieval methods with `get`.
- Add JSDoc comments with `@example` usage.

---

## 4. Cross-Domain Page Objects

When a test redirects to an external domain, create a **separate page object** for the destination.

```typescript
// Source page delegates to the destination page object
async openPartnerApp(): Promise<void> {
  await this.partnerAppLink.click();
}

// Destination page object verifies its own screen
export class PartnerAppPage {
  async verifyLandedOnPartnerApp(): Promise<void> {
    await expect(this.page).toHaveURL(/partner\.example\.com/);
    await expect(this.accountHeader).toBeVisible();
  }
}
```

**Rules:**
- One POM per domain/application.
- Source POM handles the click; target POM handles all verification.
- Register target POMs as global fixtures.
- Never define selectors for Domain B inside Domain A's page object.

---

## 5. Fixtures

### Global Page Object Fixtures

Register all page objects in `fixtures/fixtures.ts` to eliminate boilerplate:

```typescript
export const test = base.extend<{
  loginPage: LoginPage;
  dashboardPage: DashboardPage;
}>({
  loginPage: async ({ page }, use) => {
    await use(new LoginPage(page));
  },
  dashboardPage: async ({ page }, use) => {
    await use(new DashboardPage(page));
  },
});
```

### Usage in Tests

```typescript
import { test, expect } from '../../fixtures/fixtures';

test('should display dashboard', async ({ loginPage, dashboardPage }) => {
  await loginPage.goto();
  await loginPage.login(email, password);
  await expect(dashboardPage.welcomeMessage).toBeVisible();
});
```

### Benefits Over Manual Instantiation

- Eliminates repeated `new PageObject(page)` in every file.
- Provides automatic type inference.
- Single source of truth for page object wiring.
- Adding a new page object requires updating only `fixtures.ts`.

---

## 6. Waiting & Timing

### Use Playwright's Auto-Waiting

Playwright automatically waits for elements to be actionable before interactions. Lean on this:

```typescript
// ✅ Built-in auto-wait — no manual delays needed
await this.emailInput.fill(email);
await this.submitButton.click();
await expect(this.successMessage).toBeVisible();
```

### Explicit Waits (When Needed)

```typescript
// Wait for a specific load state
await this.page.waitForLoadState('networkidle');

// Wait for application readiness
await this.page.waitForFunction(() => window.myApp?.isReady);

// Wait for a spinner to disappear
await expect(this.page.locator('.loading-spinner')).not.toBeVisible();
```

### Do not use fixed waits

**Never use fixed waits** (e.g. `waitForTimeout`). They are brittle, slow down the suite, and hide real timing issues. Use condition-based waits instead.

```typescript
// ❌ Forbidden — fixed delay (not best practice)
await page.waitForTimeout(2000);
await this.page.waitForTimeout(5000);
```

**Prefer instead:** wait for a specific element or for the URL to change:

```typescript
// ✅ Wait for an element to be present/visible
await page.locator('#submit').waitFor();
await expect(page.getByRole('button', { name: 'Submit' })).toBeVisible();

// ✅ Wait for navigation / URL
await page.waitForURL('**/dashboard');
await expect(page, 'Should land on dashboard').toHaveURL(/\/dashboard/);
```

---

## 7. Assertions

### Mandatory: Descriptive Messages

Every assertion **must** include a message string explaining what is being tested:

```typescript
// ✅ Required format
await expect(element, 'Login button should be visible on page load').toBeVisible();
await expect(page, 'User should be redirected to dashboard after login').toHaveURL(/dashboard/);
await expect(items, 'The list should contain 3 items').toHaveCount(3);
await expect(otpCode, 'OTP should be 6 digits').toHaveLength(6);

// ❌ Forbidden — no description
await expect(element).toBeVisible();
```

### Assertion Categories

```typescript
// Visibility
await expect(el, 'Should be visible').toBeVisible();
await expect(el, 'Should be hidden after dismiss').not.toBeVisible();

// State
await expect(el, 'Should be enabled when valid').toBeEnabled();
await expect(el, 'Should be disabled during submission').toBeDisabled();
await expect(el, 'Checkbox should be checked').toBeChecked();

// Content
await expect(el, 'Should display welcome text').toHaveText('Welcome');
await expect(el, 'Should contain error hint').toContainText('required');
await expect(el, 'Input should retain value').toHaveValue('test@example.com');

// Navigation
await expect(page, 'Should land on settings page').toHaveURL(/settings/);

// Count
await expect(rows, 'Table should show 10 rows').toHaveCount(10);
```

---

## 8. Test Structure & Naming

### Naming Convention

Test names must describe the **expected behaviour**:

```typescript
// ✅ Specific and testable
test('should display validation error when submitting empty email field', ...);
test('should redirect to dashboard after successful login', ...);

// ❌ Vague
test('login test', ...);
test('check form', ...);
```

### Organization

```typescript
test.describe('Login Functionality', () => {
  test.beforeEach(async ({ loginPage }) => {
    await loginPage.goto();
  });

  test.describe('Email Validation', () => {
    test('should accept valid email format', async ({ loginPage }) => { ... });
    test('should reject invalid email format', async ({ loginPage }) => { ... });
  });

  test.describe('Authentication', () => {
    test('should redirect on successful login', async ({ loginPage }) => { ... });
  });
});
```

### Tags

```typescript
test('critical login flow @smoke @critical', async ({ page }) => { ... });
test('password strength validation @security', async ({ page }) => { ... });

// Run by tag: npx playwright test --grep "@smoke"
```

### Independence

- Every test must run in isolation, in any order.
- No test should depend on the outcome of another.
- Each test should set up its own preconditions and clean up after itself.

---

## 9. Credential & Data Security

### Environment-Only Credentials

All credentials must come from environment variables. No fallback values:

```typescript
// ✅ Fail-fast if missing
const email = process.env.TEST_EMAIL;
if (!email) {
  throw new Error('TEST_EMAIL environment variable is required. Set it in .env');
}

// ❌ Forbidden — hardcoded fallback
const email = process.env.TEST_EMAIL || '[email protected]';
```

### Configurable thresholds and timeouts

Store **assertion thresholds** (e.g. numeric bounds in `toBeGreaterThan`, `toBeLessThan`, min/max values) and **timeout values** as configurable environment variables (or a config factory), not as magic numbers in the script. This allows different environments (staging vs production) or CI to override them without code changes.

```typescript
// ✅ Configurable via env; document in .env.example
const minOrderTotal = Number(process.env.E2E_MIN_ORDER_TOTAL ?? 1_000);
await expect(orderTotal, 'Order total should be above threshold').toBeGreaterThan(minOrderTotal);

const emailTimeout = Number(process.env.E2E_EMAIL_TIMEOUT_MS ?? 180_000);
const { otp } = await MailiskUtils.extractOtp(..., { timeout: emailTimeout });
```

```typescript
// ❌ Hardcoded threshold and timeout
await expect(orderTotal, '...').toBeGreaterThan(1_000);
const { otp } = await MailiskUtils.extractOtp(..., { timeout: 180_000 });
```

- Document every such variable in `.env.example` (e.g. `E2E_MIN_ORDER_TOTAL=1000`, `E2E_EMAIL_TIMEOUT_MS=180000`).
- Use a sensible default in code (`?? value`) only when the env var is optional for local runs.

### Rules

- Never commit real credentials to version control.
- Never replace working credentials with `[EMAIL_REDACTED]` in functional tests.
- Use `[EMAIL_REDACTED]` only in documentation, comments, and template files.
- Store secrets in `.env` (gitignored) and reference via `process.env`.
- Login logic must live in a single place (`fixtures/fixtures.ts`), not duplicated across files.

---

## 10. Test Data Management

### DataFactory

Use `DataFactory` for generating unique, realistic test data:

```typescript
import { DataFactory } from '../utils/dataFactory';

// Unique email (timestamp + random component for parallel safety)
const email = DataFactory.generateEmailWithPrefix('signup');
// → qa_signup_1708164000000_456@yourqa.mailisk.net

// Complete user profile
const user = DataFactory.generateUserProfile();
// → { displayName, email, locale }

// Batch generation (validated: 1–50)
const emails = DataFactory.generateMultipleEmails(5);
```

### Rules

- Always use `generateEmailWithPrefix()` for traceability.
- Email local part must never exceed 64 characters.
- All emails use your configured Mailisk namespace domain (e.g. `@yourqa.mailisk.net`).
- Store generated data in variables for reuse within the same test.

### Staging Account Helpers (Staging Only)

If your QA tooling exposes staging-only helpers for account setup (create a workspace and
seed sample records), wrap them in `utils/` and call them from fixtures:

```typescript
import { createTestWorkspace, seedSampleRecords } from '../utils';

const workspace = await createTestWorkspace(request, { name: 'signup-test' });
await seedSampleRecords(request, workspace, { count: 3 });
```

- Use a consistent default workspace name for staging accounts.
- Never use staging-only helpers in production tests.

---

## 11. Email & OTP Verification

### Mailisk Integration

```typescript
import { MailiskUtils } from '../utils/index';

// Capture timestamp BEFORE triggering the email
const testStartTimestamp = Math.floor(Date.now() / 1000);

// ... trigger email send in UI ...

const { otp } = await MailiskUtils.extractOtp('yourqa', {
  to_addr_prefix: emailLocalPart,
  from_timestamp: testStartTimestamp,
}, { timeout: 180_000 });
```

### Rules

- **Always set `from_timestamp`** before the action that triggers the email — prevents stale OTPs.
- **Always set `to_addr_prefix`** — prevents cross-contamination in parallel runs.
- Use your configured Mailisk namespace (e.g. `yourqa` → `@yourqa.mailisk.net`).
- Set a reasonable timeout (2–3 minutes for transactional emails).
- Requires `MAILISK_API_KEY` in `.env`.

---

## 12. Feature Flags

Feature flags are stored in `localStorage` under `_dashboard:featureFlags`.

```typescript
import { enableFeatureFlags, disableFeatureFlags, getFeatureFlags } from '../utils';

// Navigate first — localStorage requires a loaded page
await page.goto('/');

// Enable flags — page reloads automatically
await enableFeatureFlags(page, ['new_checkout', 'dashboard_redesign']);

// Verify
const flags = await getFeatureFlags(page);
expect(flags.find(f => f.name === 'checkout_v2')?.enabled).toBe(true);

// Clean up
await disableFeatureFlags(page, ['new_checkout', 'dashboard_redesign']);
```

### Rules

- Navigate to the app **before** calling flag helpers.
- Call flag helpers **before** interacting with flagged UI.
- Never add `waitForTimeout` after flag calls — internal `waitForLoadState('networkidle')` handles it.
- `getFeatureFlags()` is read-only and does not reload.

---

## 13. File Uploads

Store generic, non-PII sample files in `test-data/`:

```
test-data/
├── documents/    # PDFs: sample-order.pdf, sample-note.pdf
└── images/       # JPG/PNG: sample-logo.png, sample-photo.png
```

```typescript
import path from 'path';

const filePath = path.join(__dirname, '../../test-data/documents/sample-order.pdf');
await page.setInputFiles('input[type="file"]', filePath);
```

### Rules

- Files must be generic — never commit real personal documents.
- Keep files under 1 MB.
- Use relative paths via `path.join(__dirname, ...)` — never absolute paths.
- Naming convention: `sample-<document-type>.<ext>`.

---

## 14. Debugging

### Recommended Workflow

1. **Trace Viewer** — most comprehensive; shows screenshots, DOM snapshots, network, console, timeline.
2. **Screenshots/Videos** — visual state at failure point.
3. **Console & Network Logs** — JavaScript errors and API failures.
4. **Debug Mode** — interactive step-through with Playwright Inspector.

### Configuration

```typescript
// playwright.config.ts
use: {
  trace: process.env.CI ? 'retain-on-failure' : 'on-first-retry',
  video: 'retain-on-failure',
  screenshot: 'only-on-failure',
}
```

### Trace Options

| Option | Use Case |
|---|---|
| `'on'` | Development — full traces for every test |
| `'on-first-retry'` | Balanced — traces only on retry |
| `'retain-on-failure'` | CI — keep traces for failed tests only |
| `'off'` | Production — fastest, no traces |

### Commands

```bash
npx playwright test --debug          # Interactive inspector
npx playwright show-trace trace.zip  # Open trace viewer
npx playwright show-report           # Open HTML report
npx playwright test --headed         # Watch tests run in browser
```

### Programmatic Debugging

```typescript
// Pause at a specific point (opens Inspector)
await page.pause();

// Capture page state on failure
test.afterEach(async ({ page }, testInfo) => {
  if (testInfo.status !== testInfo.expectedStatus) {
    await page.screenshot({ path: `test-results/failure-${testInfo.title}.png` });
  }
});
```

---

## 15. Performance & Parallelism

### Parallel Execution

```typescript
// Global parallel mode
// playwright.config.ts
fullyParallel: true,

// Suite-level parallel mode
test.describe.configure({ mode: 'parallel' });
```

### Efficient Setup

```typescript
// Share expensive setup across tests in a suite
test.beforeAll(async ({ browser }) => {
  const context = await browser.newContext();
  const page = await context.newPage();
  await performExpensiveSetup(page);
  await context.close();
});
```

### Rules

- Tests must be independent to run in parallel.
- Use unique test data per test (DataFactory with random components).
- Prefer API setup over UI setup for preconditions.
- Set performance thresholds where relevant:

```typescript
const startTime = Date.now();
await page.goto('/dashboard');
expect(Date.now() - startTime, 'Page should load within 3 seconds').toBeLessThan(3000);
```

---

## 16. Cross-Browser & Mobile

### Configuration

```typescript
// playwright.config.ts
projects: [
  { name: 'chromium', use: { ...devices['Desktop Chrome'] } },
  { name: 'firefox', use: { ...devices['Desktop Firefox'] } },
  { name: 'webkit', use: { ...devices['Desktop Safari'] } },
  { name: 'mobile-chrome', use: { ...devices['Pixel 5'] } },
  { name: 'mobile-safari', use: { ...devices['iPhone 12'] } },
],
```

### Responsive Tests

```typescript
test.describe('Mobile Experience', () => {
  test.use({ viewport: { width: 375, height: 812 } });

  test('should show mobile navigation', async ({ page }) => {
    await expect(page.getByTestId('mobile-menu'), 'Mobile menu should be visible').toBeVisible();
    await expect(page.getByTestId('desktop-sidebar'), 'Desktop sidebar should be hidden').not.toBeVisible();
  });
});
```

---

## 17. CI/CD Integration

### Separate staging and production

- **Keep staging and production clearly separated:** use different Playwright projects, different `baseURL` values, and different env files (e.g. `.env.staging`, `.env.production`) or env vars (e.g. `BASE_URL`, `E2E_STAGING_URL`, `E2E_PRODUCTION_URL`).
- Run against **staging** by default for development and healing; run against **production** only when explicitly required (e.g. smoke checks in release pipeline), and avoid destructive or flaky tests there.
- Never assume a single hardcoded URL: tests must work against the environment chosen at runtime (via env or project).

### Base URL from env or factory (no hardcoding)

- **Use environment variables or a config factory** for base URL and any environment-specific values. Do not hardcode URLs or environment names inside spec files or page objects.
- Prefer `process.env.BASE_URL` (or `E2E_BASE_URL` / `PLAYWRIGHT_BASE_URL`) with fail-fast if unset, or a small `getBaseUrl()` / `config.baseUrl` factory that reads from env.
- Document required env vars in `.env.example` (e.g. `BASE_URL=`, `E2E_STAGING_BASE_URL=`, `E2E_PRODUCTION_BASE_URL=`).
- In `playwright.config.ts`, set `use.baseURL` from env, e.g. `baseURL: process.env.BASE_URL ?? 'https://staging.example.com'`, or use multiple projects each with its own env-driven base URL.

### Environment-Specific Projects

```typescript
// Prefer env-driven base URLs; avoid hardcoding
const stagingBaseUrl = process.env.E2E_STAGING_BASE_URL ?? 'https://staging.example.com';
const productionBaseUrl = process.env.E2E_PRODUCTION_BASE_URL ?? 'https://app.your-app.com';

projects: [
  { name: 'staging', use: { baseURL: stagingBaseUrl } },
  { name: 'production', use: {
    baseURL: productionBaseUrl,
    testIgnore: /.*destructive.spec.ts/,
  }},
],
```

### GitHub Actions Example

```yaml
- name: Install Playwright
  run: npx playwright install --with-deps

- name: Run Tests
  run: npx playwright test --project=chromium

- name: Upload Report
  uses: actions/upload-artifact@v3
  if: always()
  with:
    name: playwright-report
    path: playwright-report/
```

### Cleanup

```typescript
test.afterEach(async ({ page }) => {
  await page.context().clearCookies();
  await page.context().clearPermissions();
});
```

---

## 18. Anti-Patterns

| ❌ Anti-Pattern | ✅ Correct Approach |
|---|---|
| `await page.waitForTimeout(5000)` | `await expect(element).toBeVisible()` |
| `page.locator('#app > div:nth-child(2) > input')` | `page.getByTestId('email-input')` or `page.getByRole(...)` |
| `[style*="color: rgba(0,0,0,0.48)"]` | `page.getByText('Orders')` or `page.getByTestId(...)` |
| `try { await page.click('.maybe') } catch {}` | `if (await button.isVisible()) { await button.click(); }` |
| Hardcoded credentials in test files | `process.env.TEST_EMAIL` with fail-fast validation |
| Hardcoded base URLs or env names in specs | `process.env.BASE_URL` or config factory; separate staging/production via env or projects |
| Hardcoded assertion thresholds or timeout values | `process.env.E2E_*` (e.g. `E2E_MIN_ORDER_TOTAL`, `E2E_EMAIL_TIMEOUT_MS`); document in `.env.example` |
| Assertions without description messages | Always pass a message string as the second argument |
| Manual `new PageObject(page)` in every test | Register in `fixtures/fixtures.ts` and destructure from test params |
| Selectors for Domain B inside Domain A's POM | Create a separate POM per domain |
| Unused utility functions kept "just in case" | Delete them; add back only when needed in 2+ places |
| `[EMAIL_REDACTED]` in functional test files | Use `process.env` or keep real working credentials |