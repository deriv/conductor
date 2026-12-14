import { test, expect } from '@playwright/test';

const HEAP_GROWTH_LIMIT_MB = parseInt(process.env.PERF_MEMORY_HEAP_GROWTH_MB ?? '50', 10);

test.describe('Memory Usage', () => {
  test('JS heap does not grow excessively across navigations', async ({ page }) => {
    const client = await page.context().newCDPSession(page);

    await page.goto('/');
    await page.waitForLoadState('networkidle');
    await page.waitForTimeout(500);

    // Force GC and take initial heap snapshot size
    await client.send('HeapProfiler.collectGarbage');
    const before = await client.send('Runtime.evaluate', {
      expression: 'performance.memory ? performance.memory.usedJSHeapSize : 0',
    });
    const beforeBytes = (before.result.value as number) ?? 0;

    // Simulate navigation / interaction cycle
    for (let i = 0; i < 3; i++) {
      await page.reload();
      await page.waitForLoadState('networkidle');
      await page.mouse.click(100, 100);
      await page.waitForTimeout(300);
    }

    await client.send('HeapProfiler.collectGarbage');
    const after = await client.send('Runtime.evaluate', {
      expression: 'performance.memory ? performance.memory.usedJSHeapSize : 0',
    });
    const afterBytes = (after.result.value as number) ?? 0;

    const growthMB = (afterBytes - beforeBytes) / (1024 * 1024);
    console.log(
      `Heap before: ${(beforeBytes / 1024 / 1024).toFixed(1)} MB, after: ${(afterBytes / 1024 / 1024).toFixed(1)} MB, growth: ${growthMB.toFixed(1)} MB`,
    );

    if (beforeBytes === 0) {
      console.log('performance.memory not available (not in Chromium) — skipping heap assertions');
      return;
    }

    expect(
      growthMB,
      `Heap grew by ${growthMB.toFixed(1)} MB, limit is ${HEAP_GROWTH_LIMIT_MB} MB`,
    ).toBeLessThan(HEAP_GROWTH_LIMIT_MB);
  });

  test('DOM node count does not grow unboundedly', async ({ page }) => {
    await page.goto('/');
    await page.waitForLoadState('networkidle');

    const initialCount: number = await page.evaluate(
      () => document.querySelectorAll('*').length,
    );

    // Scroll to trigger any dynamic DOM additions
    for (let i = 1; i <= 5; i++) {
      await page.evaluate((step) => window.scrollTo(0, step * window.innerHeight), i);
      await page.waitForTimeout(300);
    }

    const finalCount: number = await page.evaluate(
      () => document.querySelectorAll('*').length,
    );

    const growth = finalCount - initialCount;
    console.log(`DOM nodes: ${initialCount} → ${finalCount} (growth: ${growth})`);

    // Allow up to 500 new nodes for lazy-loaded content; flag unbounded growth
    expect(
      growth,
      `DOM grew by ${growth} nodes during scroll — potential node leak`,
    ).toBeLessThan(500);
  });
});
