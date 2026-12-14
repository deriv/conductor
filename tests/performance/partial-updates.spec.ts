import { test, expect } from '@playwright/test';

const AJAX_THRESHOLD_MS = parseInt(process.env.PERF_AJAX_RESPONSE_MS ?? '500', 10);

interface RequestTiming {
  url: string;
  duration: number;
}

test.describe('Partial Updates (AJAX/Fetch)', () => {
  test('dynamic data requests complete within threshold', async ({ page }) => {
    const timings: RequestTiming[] = [];
    const pending = new Map<string, number>();

    page.on('request', (request) => {
      const url = request.url();
      if (request.resourceType() === 'fetch' || request.resourceType() === 'xhr') {
        pending.set(url, Date.now());
      }
    });

    page.on('response', (response) => {
      const url = response.url();
      const start = pending.get(url);
      if (start !== undefined) {
        timings.push({ url, duration: Date.now() - start });
        pending.delete(url);
      }
    });

    await page.goto('/');
    await page.waitForLoadState('networkidle');

    // Trigger potential dynamic requests by interacting with the page
    await page.mouse.click(100, 100);
    await page.waitForTimeout(200);
    await page.keyboard.press('Tab');
    await page.waitForTimeout(500);

    const slowRequests = timings.filter((t) => t.duration > AJAX_THRESHOLD_MS);

    if (timings.length > 0) {
      console.log(`AJAX/fetch requests tracked: ${timings.length}`);
      console.log(
        `Slowest: ${Math.max(...timings.map((t) => t.duration))}ms`,
      );
    }

    expect(
      slowRequests,
      `${slowRequests.length} AJAX request(s) exceeded ${AJAX_THRESHOLD_MS}ms:\n${slowRequests.map((r) => `  ${r.url}: ${r.duration}ms`).join('\n')}`,
    ).toHaveLength(0);
  });
});
