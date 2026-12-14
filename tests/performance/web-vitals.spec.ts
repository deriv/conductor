import { test, expect } from '@playwright/test';

const LCP_THRESHOLD = parseInt(process.env.PERF_LCP_THRESHOLD_MS ?? '2500', 10);
const CLS_THRESHOLD = parseFloat(process.env.PERF_CLS_THRESHOLD ?? '0.1');
const INP_THRESHOLD = parseInt(process.env.PERF_INP_THRESHOLD_MS ?? '200', 10);

test.describe('Core Web Vitals', () => {
  test('LCP, CLS, and INP meet thresholds', async ({ page }) => {
    await page.addInitScript(() => {
      (window as any).__webVitals = { lcp: 0, cls: 0, inp: 0 };

      new PerformanceObserver((list) => {
        const entries = list.getEntries();
        (window as any).__webVitals.lcp =
          entries[entries.length - 1].startTime;
      }).observe({ type: 'largest-contentful-paint', buffered: true });

      new PerformanceObserver((list) => {
        let clsValue = 0;
        for (const entry of list.getEntries()) {
          if (!(entry as any).hadRecentInput) {
            clsValue += (entry as any).value;
          }
        }
        (window as any).__webVitals.cls = clsValue;
      }).observe({ type: 'layout-shift', buffered: true });

      new PerformanceObserver((list) => {
        for (const entry of list.getEntries()) {
          const duration = (entry as any).processingEnd - (entry as any).startTime;
          if (duration > (window as any).__webVitals.inp) {
            (window as any).__webVitals.inp = duration;
          }
        }
      }).observe({ type: 'event', buffered: true, durationThreshold: 16 });
    });

    await page.goto('/');
    await page.waitForLoadState('networkidle');

    // Trigger interaction to capture INP
    await page.mouse.click(100, 100);
    await page.waitForTimeout(1500);

    const vitals = await page.evaluate(() => (window as any).__webVitals);

    expect(vitals.lcp, `LCP ${vitals.lcp}ms should be < ${LCP_THRESHOLD}ms`).toBeLessThan(LCP_THRESHOLD);
    expect(vitals.cls, `CLS ${vitals.cls} should be < ${CLS_THRESHOLD}`).toBeLessThan(CLS_THRESHOLD);
    if (vitals.inp > 0) {
      expect(vitals.inp, `INP ${vitals.inp}ms should be < ${INP_THRESHOLD}ms`).toBeLessThan(INP_THRESHOLD);
    }
  });
});
