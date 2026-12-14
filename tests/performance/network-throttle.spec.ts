import { test, expect } from '@playwright/test';

const FCP_THRESHOLD = parseInt(process.env.PERF_FCP_THRESHOLD_MS ?? '2000', 10);
// Allow 2× FCP threshold under slow 3G conditions
const THROTTLED_FCP_THRESHOLD = FCP_THRESHOLD * 2;

const SLOW_3G = {
  offline: false,
  downloadThroughput: (1.6 * 1024 * 1024) / 8,
  uploadThroughput: (750 * 1024) / 8,
  latency: 150,
};

test.describe('Network Throttle', () => {
  test('page loads within acceptable time under slow 3G', async ({ page }) => {
    const client = await page.context().newCDPSession(page);
    await client.send('Network.emulateNetworkConditions', SLOW_3G);
    await client.send('Emulation.setCPUThrottlingRate', { rate: 4 });

    const startTime = Date.now();
    await page.goto('/');
    await page.waitForLoadState('domcontentloaded');
    const fcpTime = Date.now() - startTime;

    await client.send('Network.emulateNetworkConditions', {
      offline: false,
      downloadThroughput: -1,
      uploadThroughput: -1,
      latency: 0,
    });
    await client.send('Emulation.setCPUThrottlingRate', { rate: 1 });

    expect(
      fcpTime,
      `DOM content loaded in ${fcpTime}ms, expected < ${THROTTLED_FCP_THRESHOLD}ms under slow 3G`,
    ).toBeLessThan(THROTTLED_FCP_THRESHOLD);
  });
});
