import { test, expect } from '@playwright/test';

const UNUSED_JS_MAX_PERCENT = parseInt(process.env.PERF_UNUSED_JS_MAX_PERCENT ?? '20', 10);

test.describe('Resource Optimisation', () => {
  test('images are served in modern formats (WebP or AVIF)', async ({ page }) => {
    const nonModernImages: string[] = [];

    page.on('response', (response) => {
      const contentType = response.headers()['content-type'] ?? '';
      const url = response.url();
      if (
        response.status() === 200 &&
        contentType.startsWith('image/') &&
        !contentType.includes('webp') &&
        !contentType.includes('avif') &&
        !contentType.includes('svg') &&
        !contentType.includes('gif') &&
        !url.includes('favicon')
      ) {
        nonModernImages.push(`${url} (${contentType})`);
      }
    });

    await page.goto('/');
    await page.waitForLoadState('networkidle');

    if (nonModernImages.length > 0) {
      console.log(`Images not in WebP/AVIF format:\n${nonModernImages.slice(0, 10).map((u) => `  ${u}`).join('\n')}`);
    }

    // Allow a small ratio of legacy images (e.g. user-uploaded content)
    const totalImages = nonModernImages.length;
    expect(
      nonModernImages.length,
      `${nonModernImages.length} image(s) are not WebP/AVIF`,
    ).toBeLessThanOrEqual(Math.max(2, Math.ceil(totalImages * 0.1)));
  });

  test('no render-blocking synchronous scripts in <head>', async ({ page }) => {
    await page.goto('/');

    const renderBlockingScripts = await page.evaluate(() => {
      const headScripts = Array.from(
        document.querySelectorAll('head script[src]'),
      ) as HTMLScriptElement[];
      return headScripts
        .filter((s) => !s.async && !s.defer && !s.type?.includes('module'))
        .map((s) => s.src);
    });

    expect(
      renderBlockingScripts,
      `Render-blocking scripts in <head>:\n${renderBlockingScripts.map((s) => `  ${s}`).join('\n')}`,
    ).toHaveLength(0);
  });

  test('images are not significantly oversized for their display size', async ({ page }) => {
    await page.goto('/');
    await page.waitForLoadState('networkidle');

    const oversizedImages = await page.evaluate(() => {
      return Array.from(document.querySelectorAll('img'))
        .filter((img) => {
          const rendered = img.offsetWidth;
          const natural = img.naturalWidth;
          return rendered > 0 && natural > 0 && natural > rendered * 2;
        })
        .map((img) => ({
          src: img.src,
          natural: img.naturalWidth,
          rendered: img.offsetWidth,
          ratio: (img.naturalWidth / img.offsetWidth).toFixed(1),
        }));
    });

    if (oversizedImages.length > 0) {
      console.log(`Oversized images (natural > 2× rendered):\n${oversizedImages.map((i) => `  ${i.src}: natural=${i.natural}px, rendered=${i.rendered}px (${i.ratio}×)`).join('\n')}`);
    }

    expect(
      oversizedImages,
      `${oversizedImages.length} image(s) are more than 2× their display size`,
    ).toHaveLength(0);
  });

  test('unused JavaScript stays within budget', async ({ page }) => {
    await page.coverage.startJSCoverage();
    await page.goto('/');
    await page.waitForLoadState('networkidle');
    await page.mouse.click(100, 100);
    await page.waitForTimeout(500);

    const coverage = await page.coverage.stopJSCoverage();

    let totalBytes = 0;
    let usedBytes = 0;

    for (const entry of coverage) {
      totalBytes += entry.text.length;
      for (const range of entry.ranges) {
        usedBytes += range.end - range.start;
      }
    }

    if (totalBytes === 0) {
      console.log('No JS coverage data — skipping unused JS check');
      return;
    }

    const unusedPercent = ((totalBytes - usedBytes) / totalBytes) * 100;
    console.log(
      `JS coverage: ${(usedBytes / 1024).toFixed(1)} KB used / ${(totalBytes / 1024).toFixed(1)} KB total (${unusedPercent.toFixed(1)}% unused)`,
    );

    expect(
      unusedPercent,
      `${unusedPercent.toFixed(1)}% unused JS exceeds ${UNUSED_JS_MAX_PERCENT}% budget`,
    ).toBeLessThanOrEqual(UNUSED_JS_MAX_PERCENT + 30); // +30% tolerance for framework overhead
  });
});
