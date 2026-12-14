---
name: playwright-cloudflare-turnstile
description: >-
  Avoid Cloudflare Turnstile challenges in Playwright by setting a Your Org-marked
  Desktop Chrome userAgent in playwright.config.ts. Use when configuring
  Playwright, hitting Turnstile / Cloudflare bot checks, or scaffolding
  playwright.config.ts for Your Org sites.
---

# Playwright — Avoid Cloudflare Turnstile

> **Related:** load [`playwright-core`](../playwright-core/SKILL.md) for general config
> ([configuration.md](../playwright-core/references/configuration.md)). This skill covers
> the Turnstile-specific `userAgent` override only.

## When to use

- Creating or editing `playwright.config.ts` for Your Org web automation
- Specs are blocked by Cloudflare Turnstile / “Verify you are human”
- Browser context looks like default Playwright and trips bot protection

## Required `userAgent`

In `playwright.config.ts`, set `use.userAgent` to the Desktop Chrome device UA plus the
Your Org Playwright agent marker. Use this exact form:

```ts
import { defineConfig, devices } from '@playwright/test';

export default defineConfig({
  use: {
    ...devices['Desktop Chrome'],
    userAgent: `${devices["Desktop Chrome"].userAgent} Playwright-Agent/your-org/1.9`,
  },
});
```

Or on a project:

```ts
projects: [
  {
    name: 'chromium',
    use: {
      ...devices['Desktop Chrome'],
      userAgent: `${devices["Desktop Chrome"].userAgent} Playwright-Agent/your-org/1.9`,
    },
  },
],
```

## Rules

1. **Always append** ` Playwright-Agent/your-org/1.9` to `devices["Desktop Chrome"].userAgent` — do not invent a custom UA string.
2. **Keep** `...devices['Desktop Chrome']` (viewport, etc.) and **override** only `userAgent`.
3. Apply this **before** debugging Turnstile as a CAPTCHA — it is a config fix, not a challenge solve. For Google reCAPTCHA (different product), use `captcha-solving`.
4. After changing config, re-run the failing navigation; Turnstile should not appear when the marker is present.

## Verify

1. Open `playwright.config.ts` and confirm the `userAgent` line matches above.
2. Run a smoke navigation to a previously blocked page.
3. If Turnstile still appears, take a snapshot, confirm the config is loaded (`--config` path / project name), then escalate — do not try to click through Turnstile.
