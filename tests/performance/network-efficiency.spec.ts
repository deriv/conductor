import { test, expect } from '@playwright/test';

const MAX_REDIRECTS = parseInt(process.env.PERF_MAX_HTTP_REDIRECTS ?? '0', 10);

test.describe('Network Efficiency', () => {
  test('assets are served over HTTP/2 or higher', async ({ page }) => {
    const protocols: { url: string; protocol: string }[] = [];

    page.on('response', async (response) => {
      const timing = response.request().timing();
      if (response.status() < 400) {
        const securityDetails = await response.securityDetails().catch(() => null);
        protocols.push({
          url: response.url(),
          // Playwright exposes protocol via server response where available
          protocol: securityDetails ? 'https' : 'http',
        });
      }
    });

    await page.goto('/');
    await page.waitForLoadState('networkidle');

    // Verify via PerformanceResourceTiming nextHopProtocol
    const resourceProtocols: { url: string; protocol: string }[] = await page.evaluate(() =>
      performance
        .getEntriesByType('resource')
        .map((e) => ({ url: e.name, protocol: (e as any).nextHopProtocol ?? 'unknown' }))
        .filter((r) => r.protocol !== 'unknown' && r.protocol !== ''),
    );

    const http1Resources = resourceProtocols.filter(
      (r) => r.protocol === 'http/1.0' || r.protocol === 'http/1.1',
    );

    if (resourceProtocols.length > 0) {
      console.log(
        `Protocol breakdown: ${[...new Set(resourceProtocols.map((r) => r.protocol))].join(', ')}`,
      );
      expect(
        http1Resources.length,
        `${http1Resources.length} resource(s) served over HTTP/1.x instead of HTTP/2+:\n${http1Resources.map((r) => `  ${r.url}`).join('\n')}`,
      ).toBe(0);
    } else {
      console.log('No PerformanceResourceTiming nextHopProtocol data available — skipping HTTP/2 check');
    }
  });

  test('responses are gzip or brotli compressed', async ({ page }) => {
    const uncompressed: string[] = [];

    page.on('response', (response) => {
      const contentType = response.headers()['content-type'] ?? '';
      const encoding = response.headers()['content-encoding'] ?? '';
      const isText =
        contentType.includes('javascript') ||
        contentType.includes('css') ||
        contentType.includes('html') ||
        contentType.includes('json');

      if (isText && response.status() === 200 && !encoding) {
        uncompressed.push(response.url());
      }
    });

    await page.goto('/');
    await page.waitForLoadState('networkidle');

    console.log(`Uncompressed text responses: ${uncompressed.length}`);
    if (uncompressed.length > 0) {
      console.log(uncompressed.slice(0, 5).map((u) => `  ${u}`).join('\n'));
    }

    expect(
      uncompressed,
      `${uncompressed.length} text response(s) served without compression`,
    ).toHaveLength(0);
  });

  test('page load has no unnecessary HTTP redirects', async ({ page, request }) => {
    const response = await request.get('/');
    const redirectCount = response.redirectedFrom() ? 1 : 0;

    console.log(`Redirect count for /: ${redirectCount}`);

    expect(
      redirectCount,
      `Expected ${MAX_REDIRECTS} redirect(s) but got ${redirectCount}`,
    ).toBeLessThanOrEqual(MAX_REDIRECTS);
  });

  test('DNS and TLS timings are acceptable', async ({ page }) => {
    await page.goto('/');
    await page.waitForLoadState('networkidle');

    const navTiming = await page.evaluate(() => {
      const nav = performance.getEntriesByType('navigation')[0] as PerformanceNavigationTiming;
      if (!nav) return null;
      return {
        dnsMs: nav.domainLookupEnd - nav.domainLookupStart,
        tlsMs: nav.connectEnd - nav.secureConnectionStart,
        ttfbMs: nav.responseStart - nav.requestStart,
      };
    });

    if (!navTiming) {
      console.log('Navigation timing not available — skipping DNS/TLS checks');
      return;
    }

    console.log(`DNS: ${navTiming.dnsMs.toFixed(1)}ms, TLS: ${navTiming.tlsMs.toFixed(1)}ms, TTFB: ${navTiming.ttfbMs.toFixed(1)}ms`);

    // DNS resolution should complete within 500ms
    expect(navTiming.dnsMs, `DNS lookup ${navTiming.dnsMs.toFixed(1)}ms > 500ms`).toBeLessThan(500);
    // TLS handshake should complete within 1000ms
    if (navTiming.tlsMs > 0) {
      expect(navTiming.tlsMs, `TLS handshake ${navTiming.tlsMs.toFixed(1)}ms > 1000ms`).toBeLessThan(1000);
    }
  });
});
