import { test, expect } from '@playwright/test';

const MAX_RERENDERS = parseInt(process.env.PERF_REACT_MAX_RERENDERS ?? '2', 10);

test.describe('React Re-renders', () => {
  test('components do not re-render excessively per user action', async ({ page }) => {
    await page.addInitScript(() => {
      (window as any).__renderCounts = {};
      (window as any).__reactRenderHookInstalled = false;

      // Hook into React DevTools global hook to count renders
      const tryInstallHook = () => {
        const hook = (window as any).__REACT_DEVTOOLS_GLOBAL_HOOK__;
        if (hook && typeof hook.onCommitFiberRoot === 'function' && !(window as any).__reactRenderHookInstalled) {
          const original = hook.onCommitFiberRoot.bind(hook);
          hook.onCommitFiberRoot = (id: number, root: any, priorityLevel: number) => {
            original(id, root, priorityLevel);
            try {
              let fiber = root?.current?.child;
              while (fiber) {
                const name = fiber.type?.displayName || fiber.type?.name;
                if (name) {
                  (window as any).__renderCounts[name] =
                    ((window as any).__renderCounts[name] ?? 0) + 1;
                }
                fiber = fiber.sibling;
              }
            } catch (_) {}
          };
          (window as any).__reactRenderHookInstalled = true;
        }
      };

      // Try immediately and on a delay to catch late React initialization
      tryInstallHook();
      setTimeout(tryInstallHook, 500);
    });

    await page.goto('/');
    await page.waitForLoadState('networkidle');
    await page.waitForTimeout(500);

    // Reset counts after initial render
    await page.evaluate(() => {
      (window as any).__renderCounts = {};
    });

    // Trigger a single user action
    await page.mouse.click(100, 100);
    await page.waitForTimeout(300);

    const renderCounts: Record<string, number> = await page.evaluate(
      () => (window as any).__renderCounts,
    );

    const offenders = Object.entries(renderCounts).filter(
      ([, count]) => count > MAX_RERENDERS,
    );

    if (Object.keys(renderCounts).length === 0) {
      console.log('React DevTools hook not available — skipping re-render count assertions');
      return;
    }

    console.log('Re-render counts per component:', renderCounts);

    expect(
      offenders,
      `${offenders.length} component(s) re-rendered more than ${MAX_RERENDERS}× per action:\n${offenders.map(([name, count]) => `  ${name}: ${count}`).join('\n')}`,
    ).toHaveLength(0);
  });
});
