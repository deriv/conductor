import { test, expect } from '@playwright/test';

const MIN_FPS = parseInt(process.env.PERF_ANIMATION_MIN_FPS ?? '55', 10);
const SAMPLE_DURATION_MS = 1000;
const FRAME_BUDGET_MS = 1000 / MIN_FPS;

test.describe('Animation & Scroll Performance', () => {
  test('page scroll maintains acceptable frame rate', async ({ page }) => {
    await page.goto('/');
    await page.waitForLoadState('networkidle');

    // Measure FPS during continuous scroll using rAF sampling
    const fps = await page.evaluate(
      ({ sampleDuration, frameBudget }) =>
        new Promise<number>((resolve) => {
          const frames: number[] = [];
          let last = performance.now();

          const measure = (now: number) => {
            frames.push(now - last);
            last = now;
            window.scrollBy(0, 5);
            if (frames.length < sampleDuration / frameBudget) {
              requestAnimationFrame(measure);
            } else {
              const avgFrameTime =
                frames.slice(1).reduce((a, b) => a + b, 0) / (frames.length - 1);
              resolve(1000 / avgFrameTime);
            }
          };

          requestAnimationFrame(measure);
        }),
      { sampleDuration: SAMPLE_DURATION_MS, frameBudget: FRAME_BUDGET_MS },
    );

    console.log(`Measured scroll FPS: ${fps.toFixed(1)}`);

    expect(
      fps,
      `Scroll FPS ${fps.toFixed(1)} should be >= ${MIN_FPS}`,
    ).toBeGreaterThanOrEqual(MIN_FPS);
  });

  test('CSS transitions do not drop frames', async ({ page }) => {
    await page.goto('/');
    await page.waitForLoadState('networkidle');

    // Find any element with a CSS transition and trigger it
    const hasTransition = await page.evaluate(() => {
      const els = Array.from(document.querySelectorAll('*'));
      return els.some((el) => {
        const style = getComputedStyle(el);
        return style.transition && style.transition !== 'all 0s ease 0s';
      });
    });

    if (!hasTransition) {
      console.log('No CSS transitions found — skipping transition FPS test');
      return;
    }

    const fps = await page.evaluate(
      ({ sampleDuration, frameBudget }) =>
        new Promise<number>((resolve) => {
          const frames: number[] = [];
          let last = performance.now();

          // Trigger hover on the first interactive element
          const btn = document.querySelector('button, a, [role="button"]') as HTMLElement | null;
          if (btn) btn.dispatchEvent(new MouseEvent('mouseover', { bubbles: true }));

          const measure = (now: number) => {
            frames.push(now - last);
            last = now;
            if (frames.length < sampleDuration / frameBudget) {
              requestAnimationFrame(measure);
            } else {
              const avgFrameTime =
                frames.slice(1).reduce((a, b) => a + b, 0) / (frames.length - 1);
              resolve(1000 / avgFrameTime);
            }
          };
          requestAnimationFrame(measure);
        }),
      { sampleDuration: SAMPLE_DURATION_MS, frameBudget: FRAME_BUDGET_MS },
    );

    console.log(`Measured transition FPS: ${fps.toFixed(1)}`);
    expect(fps, `Transition FPS ${fps.toFixed(1)} should be >= ${MIN_FPS}`).toBeGreaterThanOrEqual(MIN_FPS);
  });
});
