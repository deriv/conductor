import { test, expect } from '@playwright/test';

const ISR_REVALIDATE_SECONDS = parseInt(
  process.env.PERF_ISR_REVALIDATE_SECONDS ?? '60',
  10,
);
// Path of a known ISR page; override via env var
const ISR_PATH = process.env.PERF_ISR_PAGE_PATH ?? '/isr-test';

test.describe('Next.js ISR Revalidation', () => {
  test.skip(
    !process.env.PERF_ISR_PAGE_PATH,
    'Set PERF_ISR_PAGE_PATH to a known ISR page to run this spec',
  );

  test('ISR page content updates after revalidation window', async ({ page, request }) => {
    // Initial visit — capture current content marker
    await page.goto(ISR_PATH);
    await page.waitForLoadState('networkidle');

    const initialText = await page
      .locator('[data-testid="isr-timestamp"], [data-isr], time, [data-revalidated]')
      .first()
      .textContent()
      .catch(() => null);

    console.log(`ISR initial content: ${initialText}`);

    // Wait for the revalidation window to pass
    console.log(`Waiting ${ISR_REVALIDATE_SECONDS}s for ISR revalidation window...`);
    await page.waitForTimeout(ISR_REVALIDATE_SECONDS * 1000 + 2000);

    // Trigger background revalidation by requesting the page via HTTP
    await request.get(ISR_PATH);
    await page.waitForTimeout(2000);

    // Reload to see the fresh content
    await page.reload();
    await page.waitForLoadState('networkidle');

    const revalidatedText = await page
      .locator('[data-testid="isr-timestamp"], [data-isr], time, [data-revalidated]')
      .first()
      .textContent()
      .catch(() => null);

    console.log(`ISR revalidated content: ${revalidatedText}`);

    expect(
      revalidatedText,
      'ISR page content should update after revalidation window',
    ).not.toBeNull();

    if (initialText && revalidatedText) {
      expect(
        revalidatedText,
        `ISR content should have changed after ${ISR_REVALIDATE_SECONDS}s`,
      ).not.toBe(initialText);
    }
  });
});
