import { defineConfig, devices } from '@playwright/test';

import { extraHttpHeaders } from './cloudflare-access-headers.js';

const baseURL = process.env.BASE_URL || 'http://localhost:3000';

export default defineConfig({
  testDir: './tests/performance',
  fullyParallel: false,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 1 : 0,
  workers: 1,
  reporter: [
    ['html', { outputFolder: 'playwright-report', open: 'never' }],
    ['json', { outputFile: 'playwright-report/results.json' }],
    ['list'],
  ],
  use: {
    baseURL,
    // Domain-scoped CF Access headers from CF_ACCESS_DOMAIN_MAP (e.g. an entry
    // for preview-agent.your-app.example.com); explicit PERF_EXTRA_HTTP_HEADERS wins.
    extraHTTPHeaders: extraHttpHeaders(baseURL),
    trace: 'on-first-retry',
    headless: true,
  },
  projects: [
    {
      name: 'chromium',
      use: { ...devices['Desktop Chrome'] },
    },
  ],
  timeout: 120_000,
  expect: {
    timeout: 30_000,
  },
});
