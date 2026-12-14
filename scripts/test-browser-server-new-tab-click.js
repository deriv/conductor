/**
 * Assert-based self-check: clicking a `target="_blank"` (with `rel="noopener"`,
 * the common real-world pattern) hyperlink via POST /act must report the new
 * tab it opens, and GET /tabs must list that tab.
 *
 * Regression test for "web quality automation engineer doesn't recognize
 * hyperlink with open in new tab" — before the fix, the new page opened by a
 * target="_blank" link was never registered anywhere (no targetId, invisible
 * to GET /tabs), so a click on such a link looked exactly like a no-op: the
 * original tab's URL/DOM never changes and the click response carried no
 * hint that anything happened.
 *
 * No test framework is set up for the Node sidecar (only `express` +
 * `playwright` are installed), so this is a plain runnable script.
 * Run with: node scripts/test-browser-server-new-tab-click.js
 */

'use strict';

const assert = require('assert');
const path = require('path');
const { spawn } = require('child_process');

// Distinct from the default 18788 so this doesn't clash with a running instance.
const PORT = 18799;
const BASE = `http://127.0.0.1:${PORT}`;

// about:blank needs no network access, so this check runs in sandboxes with
// outbound network disabled. rel="noopener" is included because Playwright's
// 'popup' event must fire for it too (it tracks CDP target creation, not
// window.opener) — noopener is the recommended real-world pattern.
const TEST_HTML = '<!doctype html><html><body>'
    + '<a id="ext" href="about:blank" target="_blank" rel="noopener">Open in new tab</a>'
    + '</body></html>';

async function req(method, urlPath, body) {
    const res = await fetch(`${BASE}${urlPath}`, {
        method,
        headers: body ? { 'Content-Type': 'application/json' } : undefined,
        body: body ? JSON.stringify(body) : undefined,
    });
    const json = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(`${method} ${urlPath} -> ${res.status}: ${JSON.stringify(json)}`);
    return json;
}

async function waitForServer(timeoutMs = 20000) {
    const deadline = Date.now() + timeoutMs;
    while (Date.now() < deadline) {
        try {
            await req('GET', '/tabs');
            return;
        } catch (_) {
            await new Promise((resolve) => setTimeout(resolve, 300));
        }
    }
    throw new Error('browser-server did not become ready in time');
}

async function main() {
    const server = spawn(
        process.execPath,
        [path.join(__dirname, '..', 'browser-server.js')],
        { env: { ...process.env, PORT: String(PORT) }, stdio: 'inherit' },
    );
    const cleanup = () => {
        try { server.kill('SIGKILL'); } catch (_) { /* already dead */ }
    };
    process.once('exit', cleanup);

    try {
        await waitForServer();

        const opened = await req('POST', '/tabs/open', {
            url: `data:text/html,${encodeURIComponent(TEST_HTML)}`,
        });
        const originalTargetId = opened.targetId;

        const clickResult = await req('POST', '/act', {
            kind: 'click',
            targetId: originalTargetId,
            selector: '#ext',
        });

        assert.ok(clickResult.newTab, 'click response should report the tab opened by target="_blank"');
        assert.strictEqual(clickResult.newTab.url, 'about:blank');
        assert.notStrictEqual(clickResult.newTab.targetId, originalTargetId);

        const { tabs } = await req('GET', '/tabs');
        assert.strictEqual(tabs.length, 2, `expected 2 tabs (original + new tab), got ${tabs.length}`);
        assert.ok(
            tabs.some((t) => t.targetId === clickResult.newTab.targetId),
            'GET /tabs should list the tab opened by the target="_blank" link',
        );

        console.log('new-tab click self-check passed.');
    } finally {
        cleanup();
    }
}

main().catch((err) => {
    console.error(err);
    process.exitCode = 1;
});
