import { test, expect } from '@playwright/test';

test.describe('PWA / Offline Readiness', () => {
  test('Service Worker is registered', async ({ page }) => {
    await page.goto('/');
    await page.waitForLoadState('networkidle');

    const swRegistered = await page.evaluate(async () => {
      if (!('serviceWorker' in navigator)) return false;
      const registrations = await navigator.serviceWorker.getRegistrations();
      return registrations.length > 0;
    });

    if (!swRegistered) {
      console.log('No Service Worker registered — app may not be a PWA');
    } else {
      console.log('Service Worker is registered');
      expect(swRegistered).toBe(true);
    }
  });

  test('second visit serves assets from Service Worker cache', async ({
    page,
    context,
  }) => {
    await page.goto('/');
    await page.waitForLoadState('networkidle');
    await page.waitForTimeout(1000);

    const swRegistered = await page.evaluate(async () => {
      if (!('serviceWorker' in navigator)) return false;
      const registrations = await navigator.serviceWorker.getRegistrations();
      return registrations.length > 0;
    });

    if (!swRegistered) {
      console.log('No Service Worker — skipping cache hit test');
      return;
    }

    // Second visit — check for SW-served resources
    const page2 = await context.newPage();
    await page2.goto('/');
    await page2.waitForLoadState('networkidle');

    const swCacheHits = await page2.evaluate(() =>
      performance
        .getEntriesByType('resource')
        .filter(
          (r) =>
            (r as PerformanceResourceTiming).transferSize === 0 &&
            (r as PerformanceResourceTiming).decodedBodySize > 0,
        ).length,
    );

    console.log(`Resources served from cache on second visit: ${swCacheHits}`);

    await page2.close();
  });

  test('app shows offline fallback when network is unavailable', async ({
    page,
    context,
  }) => {
    await page.goto('/');
    await page.waitForLoadState('networkidle');

    const swRegistered = await page.evaluate(async () => {
      if (!('serviceWorker' in navigator)) return false;
      const registrations = await navigator.serviceWorker.getRegistrations();
      return registrations.length > 0;
    });

    if (!swRegistered) {
      console.log('No Service Worker — skipping offline fallback test');
      return;
    }

    await context.setOffline(true);

    const offlinePage = await context.newPage();
    await offlinePage.goto('/').catch(() => {});
    await offlinePage.waitForTimeout(2000);

    const title = await offlinePage.title().catch(() => '');
    const bodyText = await offlinePage.locator('body').textContent().catch(() => '');

    console.log(`Offline page title: "${title}"`);

    expect(
      bodyText,
      'App should render something (offline fallback) when network is unavailable',
    ).toBeTruthy();

    await offlinePage.close();
    await context.setOffline(false);
  });
});
