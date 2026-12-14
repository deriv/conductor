---
name: playwright-pom
description: Page Object Model patterns for Playwright — when to use POM, how to structure page objects, and when fixtures or helpers are a better fit.
---

# Playwright Page Object Model

> Structure your test code for maintainability — know when POM helps and when simpler patterns win.

**2 guides** covering Page Object Model implementation and the decision framework for choosing between POM, fixtures, and helpers.

## POM shape (`{QUALITY_AUTOMATION_REPO}`)

When writing specs for your-app.com web in `{QUALITY_AUTOMATION_REPO}`, match the existing Page Object
pattern (see also `playwright-core` →
[home-app-structure.md](../playwright-core/references/home-app-structure.md)).
For `{MOBILE_APP_REPO}`, match that clone's POM / fixtures layout. Conventions:

1. **File:** `playwright/pages/<Name>Page.ts`.
2. **Structure inside the class:** **LOCATORS → ACTIONS → VERIFICATIONS**.
   - Locators are getters (`get emailInput(): Locator`).
   - Specs must not inline `page.getByTestId(...)` for UI covered by a POM.
3. **Wire fixtures:** register every new page on `playwright/fixtures/fixtures.ts` and import `test` / `expect` from that fixtures file — never from
   `@playwright/test` directly.
4. Prefer extending an existing page object over inventing a parallel one. Skim
   `playwright/pages/` in the clone for patterns before adding files.

## Guide Index

| Topic | Guide |
|---|---|
| Page Object Model patterns | [page-object-model.md](references/page-object-model.md) |
| POM vs fixtures vs helpers | [pom-vs-fixtures-vs-helpers.md](references/pom-vs-fixtures-vs-helpers.md) |
