import { test, expect } from '@playwright/test';

test.describe('Resource Hints', () => {
  test('critical resources have preload or prefetch hints', async ({ page }) => {
    await page.goto('/');
    await page.waitForLoadState('networkidle');

    const hints = await page.evaluate(() => {
      const preloads = Array.from(
        document.querySelectorAll('link[rel="preload"]'),
      ).map((el) => ({
        rel: 'preload',
        href: (el as HTMLLinkElement).href,
        as: (el as HTMLLinkElement).as,
      }));

      const prefetches = Array.from(
        document.querySelectorAll('link[rel="prefetch"]'),
      ).map((el) => ({
        rel: 'prefetch',
        href: (el as HTMLLinkElement).href,
        as: (el as HTMLLinkElement).as,
      }));

      const preconnects = Array.from(
        document.querySelectorAll('link[rel="preconnect"], link[rel="dns-prefetch"]'),
      ).map((el) => ({
        rel: (el as HTMLLinkElement).rel,
        href: (el as HTMLLinkElement).href,
      }));

      return { preloads, prefetches, preconnects };
    });

    console.log(`Resource hints found:`);
    console.log(`  preload: ${hints.preloads.length}`);
    console.log(`  prefetch: ${hints.prefetches.length}`);
    console.log(`  preconnect/dns-prefetch: ${hints.preconnects.length}`);

    // At least some resource hints should be present for a modern web app
    const totalHints = hints.preloads.length + hints.prefetches.length + hints.preconnects.length;
    expect(
      totalHints,
      'No resource hints (preload/prefetch/preconnect) found — consider adding them for key resources',
    ).toBeGreaterThan(0);
  });

  test('preloaded resources are actually used within the page', async ({ page }) => {
    const loadedUrls = new Set<string>();

    page.on('response', (response) => {
      if (response.status() === 200) {
        loadedUrls.add(response.url());
      }
    });

    await page.goto('/');
    await page.waitForLoadState('networkidle');

    const preloadedHrefs: string[] = await page.evaluate(() =>
      Array.from(document.querySelectorAll('link[rel="preload"]')).map(
        (el) => (el as HTMLLinkElement).href,
      ),
    );

    const unusedPreloads = preloadedHrefs.filter(
      (href) => href && !loadedUrls.has(href),
    );

    if (unusedPreloads.length > 0) {
      console.log(`Unused preloads:\n${unusedPreloads.map((u) => `  ${u}`).join('\n')}`);
    }

    // Allow at most 1 unused preload (e.g. font fallback not triggered)
    expect(
      unusedPreloads.length,
      `${unusedPreloads.length} preloaded resource(s) were not used`,
    ).toBeLessThanOrEqual(1);
  });

  test('third-party origins have preconnect hints', async ({ page }) => {
    await page.goto('/');
    await page.waitForLoadState('networkidle');

    const pageOrigin = new URL(page.url()).origin;

    const thirdPartyOrigins = await page.evaluate((origin) => {
      const resources = performance.getEntriesByType('resource') as PerformanceResourceTiming[];
      const origins = new Set<string>();
      for (const r of resources) {
        try {
          const o = new URL(r.name).origin;
          if (o !== origin) origins.add(o);
        } catch (_) {}
      }
      return Array.from(origins);
    }, pageOrigin);

    const preconnectedOrigins = await page.evaluate(() =>
      Array.from(
        document.querySelectorAll('link[rel="preconnect"], link[rel="dns-prefetch"]'),
      ).map((el) => {
        try {
          return new URL((el as HTMLLinkElement).href).origin;
        } catch (_) {
          return '';
        }
      }),
    );

    const missingPreconnects = thirdPartyOrigins.filter(
      (origin) => !preconnectedOrigins.includes(origin),
    );

    if (missingPreconnects.length > 0) {
      console.log(
        `Third-party origins without preconnect hints:\n${missingPreconnects.map((o) => `  ${o}`).join('\n')}`,
      );
    }

    // Report but don't fail — preconnects are advisory
    console.log(
      `Third-party origins: ${thirdPartyOrigins.length}, with preconnect: ${thirdPartyOrigins.length - missingPreconnects.length}`,
    );
  });
});
