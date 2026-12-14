import { test, expect } from '@playwright/test';

const LAZY_ASSET_LOAD_MS = parseInt(process.env.PERF_LAZY_ASSET_LOAD_MS ?? '1000', 10);

test.describe('Lazy Loading', () => {
  test('lazy-loaded assets load within threshold after scroll trigger', async ({ page }) => {
    await page.addInitScript(() => {
      (window as any).__lazyTimings = {};
      const observer = new PerformanceObserver((list) => {
        for (const entry of list.getEntries()) {
          const name = entry.name;
          if (
            name.includes('lazy') ||
            name.includes('chunk') ||
            entry.initiatorType === 'img'
          ) {
            (window as any).__lazyTimings[name] = {
              start: entry.startTime,
              duration: entry.duration,
            };
          }
        }
      });
      observer.observe({ type: 'resource', buffered: true });
    });

    await page.goto('/');
    await page.waitForLoadState('networkidle');

    const beforeScroll = await page.evaluate(() =>
      Object.keys((window as any).__lazyTimings).length,
    );

    // Scroll down in steps to trigger lazy loading
    for (let i = 1; i <= 5; i++) {
      await page.evaluate((step) => {
        window.scrollTo({ top: step * window.innerHeight, behavior: 'smooth' });
      }, i);
      await page.waitForTimeout(500);
    }

    await page.waitForTimeout(LAZY_ASSET_LOAD_MS);

    const lazyTimings: Record<string, { start: number; duration: number }> =
      await page.evaluate(() => (window as any).__lazyTimings);

    const afterScroll = Object.keys(lazyTimings).length;
    console.log(`Lazy resources loaded after scroll: ${afterScroll - beforeScroll}`);

    const slowAssets = Object.entries(lazyTimings).filter(
      ([, t]) => t.duration > LAZY_ASSET_LOAD_MS,
    );

    expect(
      slowAssets,
      `${slowAssets.length} lazy asset(s) exceeded ${LAZY_ASSET_LOAD_MS}ms: ${slowAssets.map(([url]) => url).join(', ')}`,
    ).toHaveLength(0);
  });
});
