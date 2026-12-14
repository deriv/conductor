import { test, expect } from '@playwright/test';

const LONG_TASK_MAX_MS = parseInt(process.env.PERF_LONG_TASK_MAX_MS ?? '50', 10);

test.describe('Long Tasks / Main Thread', () => {
  test('no long tasks block the main thread during page load and interaction', async ({ page }) => {
    await page.addInitScript(() => {
      (window as any).__longTasks = [] as { duration: number; startTime: number }[];
      new PerformanceObserver((list) => {
        for (const entry of list.getEntries()) {
          (window as any).__longTasks.push({
            duration: entry.duration,
            startTime: entry.startTime,
          });
        }
      }).observe({ type: 'longtask', buffered: true });
    });

    await page.goto('/');
    await page.waitForLoadState('networkidle');

    // Trigger user interactions
    await page.mouse.click(100, 100);
    await page.keyboard.press('Tab');
    await page.waitForTimeout(500);

    const longTasks: { duration: number; startTime: number }[] = await page.evaluate(
      () => (window as any).__longTasks,
    );

    const violations = longTasks.filter((t) => t.duration > LONG_TASK_MAX_MS);

    if (longTasks.length > 0) {
      console.log(`Long tasks detected: ${longTasks.length}`);
      console.log(`Max duration: ${Math.max(...longTasks.map((t) => t.duration)).toFixed(1)}ms`);
    }

    expect(
      violations,
      `${violations.length} task(s) exceeded ${LONG_TASK_MAX_MS}ms:\n${violations.map((t) => `  ${t.duration.toFixed(1)}ms at t=${t.startTime.toFixed(0)}ms`).join('\n')}`,
    ).toHaveLength(0);
  });

  test('main thread metrics are within healthy bounds', async ({ page }) => {
    const client = await page.context().newCDPSession(page);
    await page.goto('/');
    await page.waitForLoadState('networkidle');

    const metricsResult = await client.send('Performance.getMetrics');
    const metrics = Object.fromEntries(
      metricsResult.metrics.map((m: { name: string; value: number }) => [m.name, m.value]),
    );

    console.log('CDP Performance metrics:', {
      ScriptDuration: metrics.ScriptDuration?.toFixed(3),
      TaskDuration: metrics.TaskDuration?.toFixed(3),
      LayoutDuration: metrics.LayoutDuration?.toFixed(3),
      RecalcStyleDuration: metrics.RecalcStyleDuration?.toFixed(3),
    });

    // ScriptDuration is in seconds; flag if JS execution takes > 5s total
    if (metrics.ScriptDuration !== undefined) {
      expect(
        metrics.ScriptDuration,
        `Total script execution time ${metrics.ScriptDuration.toFixed(2)}s is excessive`,
      ).toBeLessThan(5);
    }
  });
});
