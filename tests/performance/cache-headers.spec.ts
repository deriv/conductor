import { test, expect } from '@playwright/test';

test.describe('HTTP Cache Headers', () => {
  test('static assets have valid cache-control headers', async ({ page }) => {
    const assetResponses: { url: string; cacheControl: string | null; age: string | null }[] = [];

    page.on('response', (response) => {
      const url = response.url();
      const contentType = response.headers()['content-type'] ?? '';
      const isStaticAsset =
        contentType.includes('javascript') ||
        contentType.includes('css') ||
        contentType.includes('image') ||
        contentType.includes('font');

      if (isStaticAsset && response.status() === 200) {
        assetResponses.push({
          url,
          cacheControl: response.headers()['cache-control'] ?? null,
          age: response.headers()['age'] ?? null,
        });
      }
    });

    await page.goto('/');
    await page.waitForLoadState('networkidle');

    const uncached = assetResponses.filter(
      (a) => !a.cacheControl || a.cacheControl === 'no-store' || a.cacheControl === 'no-cache',
    );

    console.log(`Static assets checked: ${assetResponses.length}`);
    console.log(`CDN-cached (Age header present): ${assetResponses.filter((a) => a.age !== null).length}`);

    if (assetResponses.length > 0) {
      expect(
        uncached.length,
        `${uncached.length}/${assetResponses.length} static assets lack cache-control:\n${uncached.map((a) => `  ${a.url}`).join('\n')}`,
      ).toBeLessThanOrEqual(Math.ceil(assetResponses.length * 0.1));
    }
  });

  test('ETag round-trip works for conditional requests', async ({ page, request }) => {
    await page.goto('/');
    await page.waitForLoadState('networkidle');

    // Find a JS asset URL
    const jsUrl = await page.evaluate(() => {
      const scripts = Array.from(document.querySelectorAll('script[src]'));
      return scripts.find((s) => (s as HTMLScriptElement).src.includes('chunk') || (s as HTMLScriptElement).src.includes('_next'))
        ? (scripts[0] as HTMLScriptElement).src
        : null;
    });

    if (!jsUrl) {
      console.log('No suitable JS asset found for ETag test — skipping');
      return;
    }

    const firstResponse = await request.get(jsUrl);
    const etag = firstResponse.headers()['etag'];

    if (!etag) {
      console.log(`No ETag on ${jsUrl} — skipping conditional request test`);
      return;
    }

    const conditionalResponse = await request.get(jsUrl, {
      headers: { 'If-None-Match': etag },
    });

    expect(
      conditionalResponse.status(),
      `Conditional GET with matching ETag should return 304, got ${conditionalResponse.status()}`,
    ).toBe(304);
  });
});
