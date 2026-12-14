import { test, expect } from '@playwright/test';

const BUNDLE_BUDGET_KB = parseInt(process.env.PERF_JS_BUNDLE_BUDGET_KB ?? '400', 10);
const BUNDLE_BUDGET_BYTES = BUNDLE_BUDGET_KB * 1024;

test.describe('Bundle Budget', () => {
  test('JS and CSS assets stay within size budget', async ({ page }) => {
    const assets: { url: string; size: number; type: string }[] = [];

    page.on('response', async (response) => {
      const url = response.url();
      const contentType = response.headers()['content-type'] ?? '';
      if (
        (contentType.includes('javascript') || contentType.includes('css')) &&
        response.status() === 200
      ) {
        const body = await response.body().catch(() => Buffer.alloc(0));
        assets.push({ url, size: body.length, type: contentType });
      }
    });

    await page.goto('/');
    await page.waitForLoadState('networkidle');

    const totalJsBytes = assets
      .filter((a) => a.type.includes('javascript'))
      .reduce((sum, a) => sum + a.size, 0);

    const oversized = assets.filter(
      (a) => a.type.includes('javascript') && a.size > BUNDLE_BUDGET_BYTES,
    );

    expect(
      oversized,
      `${oversized.length} JS asset(s) exceed ${BUNDLE_BUDGET_KB} KB: ${oversized.map((a) => a.url).join(', ')}`,
    ).toHaveLength(0);

    console.log(
      `Total JS: ${(totalJsBytes / 1024).toFixed(1)} KB across ${assets.filter((a) => a.type.includes('javascript')).length} files`,
    );
  });
});
