import { test, expect } from '@playwright/test';

const THIRD_PARTY_FCP_DELAY_MS = parseInt(
  process.env.PERF_THIRD_PARTY_FCP_DELAY_MS ?? '500',
  10,
);

async function measureFCP(page: any): Promise<number> {
  await page.addInitScript(() => {
    (window as any).__fcp = 0;
    new PerformanceObserver((list) => {
      for (const entry of list.getEntries()) {
        if (entry.name === 'first-contentful-paint') {
          (window as any).__fcp = entry.startTime;
        }
      }
    }).observe({ type: 'paint', buffered: true });
  });
  await page.goto('/');
  await page.waitForLoadState('networkidle');
  await page.waitForTimeout(500);
  return page.evaluate(() => (window as any).__fcp as number);
}

test.describe('Third-Party Script Impact', () => {
  test('baseline FCP without third-party scripts', async ({ page }) => {
    const pageOrigin = new URL(process.env.BASE_URL ?? 'http://localhost:3000').origin;

    await page.route('**/*', (route) => {
      try {
        const requestOrigin = new URL(route.request().url()).origin;
        if (requestOrigin !== pageOrigin) {
          return route.abort();
        }
      } catch (_) {}
      return route.continue();
    });

    const blockedFCP = await measureFCP(page);
    console.log(`FCP with third-parties blocked: ${blockedFCP.toFixed(1)}ms`);

    // Store for comparison in the next test
    (global as any).__blockedFCP = blockedFCP;
  });

  test('third-party scripts do not delay FCP excessively', async ({ page }) => {
    const unthrottledFCP = await measureFCP(page);
    const blockedFCP = (global as any).__blockedFCP ?? 0;

    console.log(`FCP unblocked: ${unthrottledFCP.toFixed(1)}ms`);
    console.log(`FCP blocked: ${blockedFCP.toFixed(1)}ms`);

    if (blockedFCP > 0) {
      const delay = unthrottledFCP - blockedFCP;
      console.log(`Third-party FCP delay: ${delay.toFixed(1)}ms`);

      expect(
        delay,
        `Third-party scripts delayed FCP by ${delay.toFixed(1)}ms (threshold: ${THIRD_PARTY_FCP_DELAY_MS}ms)`,
      ).toBeLessThan(THIRD_PARTY_FCP_DELAY_MS);
    }
  });

  test('identify third-party script load times', async ({ page }) => {
    const pageOrigin = new URL(process.env.BASE_URL ?? 'http://localhost:3000').origin;

    await page.goto('/');
    await page.waitForLoadState('networkidle');

    const thirdPartyResources = await page.evaluate((origin) => {
      return performance
        .getEntriesByType('resource')
        .filter((r) => {
          try {
            return new URL(r.name).origin !== origin;
          } catch (_) {
            return false;
          }
        })
        .map((r) => ({
          url: r.name,
          duration: r.duration,
          type: (r as PerformanceResourceTiming).initiatorType,
        }))
        .sort((a, b) => b.duration - a.duration);
    }, pageOrigin);

    if (thirdPartyResources.length > 0) {
      console.log(`Top third-party resources by load time:`);
      thirdPartyResources.slice(0, 10).forEach((r) => {
        console.log(`  ${r.duration.toFixed(1)}ms [${r.type}] ${r.url}`);
      });
    } else {
      console.log('No third-party resources detected');
    }

    const slowScripts = thirdPartyResources.filter(
      (r) => r.type === 'script' && r.duration > THIRD_PARTY_FCP_DELAY_MS,
    );

    expect(
      slowScripts,
      `${slowScripts.length} third-party script(s) took > ${THIRD_PARTY_FCP_DELAY_MS}ms to load`,
    ).toHaveLength(0);
  });
});
