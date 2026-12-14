/**
 * Browser Control Server
 * Provides HTTP API for browser automation using Playwright
 */

const express = require('express');
const { chromium, devices } = require('playwright');
const path = require('path');
const fs = require('fs');
const { cfAccessHeadersForUrl } = require('./cloudflare-access-headers');

// Cloudflare Access service tokens live only in this pod's environment
// (CF_ACCESS_DOMAIN_MAP in the server environment). Headers are attached per
// request — never exposed through the API — so agents never handle the values.
const CF_ACCESS_AUTO_INJECT = Boolean((process.env.CF_ACCESS_DOMAIN_MAP || '').trim());

const app = express();
const JSON_LIMIT_DEFAULT = '100kb';
const JSON_LIMIT_AXE = '10mb';
const JSON_LIMIT_DEFAULT_BYTES = 100 * 1024;

function isAxeScanJson(buf) {
    const head = buf.toString('utf8', 0, Math.min(buf.length, 4096));
    return /"(?:kind|actionType|actType)"\s*:\s*"axe_scan"/.test(head);
}

// Default 100kb. 10mb only for kind=axe_scan (evaluate inject still 413s —
// keep that Python fallback until we confirm axe_scan on the sidecar).
app.use((req, res, next) => {
    const declared = Number.parseInt(req.headers['content-length'] || '0', 10);
    express.json({
        limit: declared > JSON_LIMIT_DEFAULT_BYTES ? JSON_LIMIT_AXE : JSON_LIMIT_DEFAULT,
        verify: (_req, _res, buf) => {
            if (buf.length <= JSON_LIMIT_DEFAULT_BYTES) {
                return;
            }
            if (!isAxeScanJson(buf)) {
                const err = new Error('request entity too large');
                err.status = 413;
                err.statusCode = 413;
                err.type = 'entity.too.large';
                throw err;
            }
        },
    })(req, res, next);
});
const PORT = process.env.PORT || 18788;
const MAX_NETWORK_REQUESTS_PER_TAB = 500;
const EVALUATE_TIMEOUT_MS = parseInt(process.env.EVALUATE_TIMEOUT_MS) || 240000;
const DEFAULT_ACTION_TIMEOUT_MS = parseInt(process.env.DEFAULT_ACTION_TIMEOUT_MS) || 60000;
// A missing or blocked UI target is not helped by retrying for the full action
// timeout. Keep clicks responsive so callers can snapshot and choose a fresh ref.
const CLICK_ACTION_TIMEOUT_MS = parseInt(process.env.CLICK_ACTION_TIMEOUT_MS) || Math.min(DEFAULT_ACTION_TIMEOUT_MS, 30000);
const TAB_IDLE_TIMEOUT_MS = parseInt(process.env.TAB_IDLE_TIMEOUT_MS) || 10 * 60 * 1000; // 10 minutes
const TAB_SWEEP_INTERVAL_MS = 60 * 1000; // sweep every minute
let browser = null;
let contexts = new Map();       // profileId -> BrowserContext
let tabProfiles = new Map();    // targetId  -> profileId
let pages = new Map();
let pageTargetIds = new WeakMap(); // Page -> targetId (reverse of `pages`, for popup/page-event lookups)
let networkRequests = new Map();
let consoleMessages = new Map();
let dialogHandlers = new Map();
let tabLastActivity = new Map(); // targetId -> timestamp (ms) of last interaction

function touchTab(targetId) {
    if (targetId) tabLastActivity.set(targetId, Date.now());
}

function clearBrowserState() {
    contexts.clear();
    tabProfiles.clear();
    pages.clear();
    networkRequests.clear();
    consoleMessages.clear();
    dialogHandlers.clear();
    tabLastActivity.clear();
}

async function initBrowser() {
    if (browser && browser.isConnected()) {
        return;
    }

    if (browser) {
        console.warn('Browser disconnected — reinitializing...');
        browser = null;
        clearBrowserState();
    }

    try {
        console.log('Initializing browser...');
        browser = await chromium.launch({
            headless: true,
            args: [
                '--no-sandbox',
                '--disable-setuid-sandbox',
                '--use-gl=swiftshader',
                '--enable-webgl',
                '--disable-dev-shm-usage',
                '--no-first-run',
                '--disable-features=BlockThirdPartyCookies',
                // Stealth: remove automation-related Blink features and flags
                '--disable-blink-features=AutomationControlled',
                '--exclude-switches=enable-automation',
                // Suppress infobars and automation banners
                '--disable-infobars',
                // Randomise window size slightly so it doesn't look like a fixed headless viewport
                '--window-size=1280,800',
                // Suppress "Chrome is being controlled by automated test software" banner
                '--disable-extensions',
                // Removing this flag keeps Chrome's default mDNS obfuscation for WebRTC
                // ICE candidates, which prevents the container's real local IP from
                // being exposed to target websites via WebRTC.
                // '--disable-features=WebRtcHideLocalIpsWithMdns', // DO NOT re-enable: exposes real IP
            ]
        });

        browser.on('disconnected', () => {
            console.warn('Browser process disconnected unexpectedly');
            browser = null;
            clearBrowserState();
        });

        console.log('Browser initialized successfully');
    } catch (error) {
        console.error('Failed to initialize browser:', error);
        browser = null;
        throw error;
    }
}

// ── Profile helpers ───────────────────────────────────────────────────────

let _tabCounter = 0;

function getProfile(req) {
    const raw = (req.query.profile || '').trim();
    // 'openclaw' is the legacy name for the default managed browser — normalise it
    // so that profile="openclaw" and no-profile requests share the same context.
    if (!raw || raw === 'openclaw') return 'default';
    return raw;
}

const DEFAULT_VIEWPORT = { width: 1280, height: 800 };

/** Parse and clamp optional width/height from an act/open/start body. */
function parseViewportSize(body) {
    if (!body || typeof body !== 'object') return null;
    const w = parseInt(body.width, 10);
    const h = parseInt(body.height, 10);
    if (!Number.isFinite(w) || !Number.isFinite(h) || w < 1 || h < 1) return null;
    // Cap absurd sizes so a bad LLM input cannot blow up Chromium memory.
    return {
        width: Math.min(Math.floor(w), 3840),
        height: Math.min(Math.floor(h), 2160),
    };
}

async function applyViewport(page, viewport) {
    if (!page || !viewport) return;
    await page.setViewportSize(viewport);
    // Playwright's setViewportSize updates the page viewport but leaves context
    // `screen` at creation-time values. Sync screen metrics via CDP so
    // screen.width/height and screen-based media queries match.
    // deviceScaleFactor stays 1 so CSS px == screenshot px (init-script DPR
    // spoofing is fingerprint-only and must not inflate capture resolution).
    try {
        const session = await page.context().newCDPSession(page);
        await session.send('Emulation.setDeviceMetricsOverride', {
            width: viewport.width,
            height: viewport.height,
            deviceScaleFactor: 1,
            mobile: false,
            screenWidth: viewport.width,
            screenHeight: viewport.height,
        });
    } catch (_) {
        // CDP optional — setViewportSize alone is enough for CSS layout.
    }
}

async function getOrCreateContext(profileId = 'default', viewport = null) {
    if (contexts.has(profileId)) return contexts.get(profileId);
    const size = viewport || DEFAULT_VIEWPORT;

    const ctx = await browser.newContext({
        locale: 'en-US',
        // Match playwright-cloudflare-turnstile: Desktop Chrome UA + custom marker
        userAgent: `${devices['Desktop Chrome'].userAgent} Playwright-Agent/your-org/1.9`,
        viewport: size,
        screen: size,
        // Keep captures 1:1 with CSS viewport. Init-script still spoofs
        // window.devicePixelRatio for fingerprinting without affecting pixels.
        deviceScaleFactor: 1,
    });
    if (CF_ACCESS_AUTO_INJECT) {
        // Domain-scoped CF Access headers: only requests whose hostname has a
        // CF_ACCESS_DOMAIN_MAP entry get the service-token pair — nothing leaks
        // to other origins, and agents never see the values.
        await ctx.route('**/*', (route) => {
            const cfHeaders = cfAccessHeadersForUrl(route.request().url());
            if (Object.keys(cfHeaders).length === 0) {
                return route.continue();
            }
            return route.continue({
                headers: { ...route.request().headers(), ...cfHeaders },
            });
        });
    }
    await ctx.addInitScript(() => {
        // ── 1. Remove webdriver flag ──────────────────────────────────────────
        Object.defineProperty(navigator, 'webdriver', { get: () => undefined });

        // ── 2. Expose window.chrome (absent in headless, checked by Google) ──
        window.chrome = {
            app: { isInstalled: false, InstallState: { DISABLED: 'disabled', INSTALLED: 'installed', NOT_INSTALLED: 'not_installed' }, RunningState: { CANNOT_RUN: 'cannot_run', READY_TO_RUN: 'ready_to_run', RUNNING: 'running' } },
            runtime: {
                OnInstalledReason: { CHROME_UPDATE: 'chrome_update', INSTALL: 'install', SHARED_MODULE_UPDATE: 'shared_module_update', UPDATE: 'update' },
                OnRestartRequiredReason: { APP_UPDATE: 'app_update', OS_UPDATE: 'os_update', PERIODIC: 'periodic' },
                PlatformArch: { ARM: 'arm', ARM64: 'arm64', MIPS: 'mips', MIPS64: 'mips64', X86_32: 'x86-32', X86_64: 'x86-64' },
                PlatformOs: { ANDROID: 'android', CROS: 'cros', LINUX: 'linux', MAC: 'mac', OPENBSD: 'openbsd', WIN: 'win' },
                RequestUpdateCheckStatus: { NO_UPDATE: 'no_update', THROTTLED: 'throttled', UPDATE_AVAILABLE: 'update_available' },
            },
        };

        // ── 3. Fix permissions.query for notifications (headless returns 'denied') ──
        const _originalPermissionsQuery = window.navigator.permissions.query.bind(window.navigator.permissions);
        window.navigator.permissions.__proto__.query = (params) =>
            params.name === 'notifications'
                ? Promise.resolve({ state: Notification.permission, onchange: null })
                : _originalPermissionsQuery(params);

        // ── 4. Populate navigator.plugins (empty in headless) ─────────────────
        const _makeMimeType = (type, desc, suffixes) =>
            Object.assign(Object.create(MimeType.prototype), { type, description: desc, suffixes, enabledPlugin: null });
        const _makePlugin = (name, desc, filename, mimes) => {
            const p = Object.assign(Object.create(Plugin.prototype), { name, description: desc, filename, length: mimes.length });
            mimes.forEach((m, i) => { p[i] = m; m.enabledPlugin = p; });
            return p;
        };
        const _pdfMime1 = _makeMimeType('application/pdf', 'Portable Document Format', 'pdf');
        const _pdfMime2 = _makeMimeType('text/pdf', 'Portable Document Format', 'pdf');
        const _plugins = [
            _makePlugin('PDF Viewer', 'Portable Document Format', 'internal-pdf-viewer', [_pdfMime1, _pdfMime2]),
            _makePlugin('Chrome PDF Viewer', 'Portable Document Format', 'internal-pdf-viewer', [_pdfMime1, _pdfMime2]),
            _makePlugin('Chromium PDF Viewer', 'Portable Document Format', 'internal-pdf-viewer', [_pdfMime1, _pdfMime2]),
            _makePlugin('Microsoft Edge PDF Viewer', 'Portable Document Format', 'internal-pdf-viewer', [_pdfMime1, _pdfMime2]),
            _makePlugin('WebKit built-in PDF', 'Portable Document Format', 'internal-pdf-viewer', [_pdfMime1, _pdfMime2]),
        ];
        Object.defineProperty(navigator, 'plugins', {
            get: () => Object.assign(_plugins, { namedItem: (n) => _plugins.find(p => p.name === n) || null, item: (i) => _plugins[i] || null, refresh: () => {} }),
        });
        Object.defineProperty(navigator, 'mimeTypes', {
            get: () => {
                const m = [_pdfMime1, _pdfMime2];
                return Object.assign(m, { namedItem: (n) => m.find(x => x.type === n) || null, item: (i) => m[i] || null });
            },
        });

        // ── 5. Realistic language list ────────────────────────────────────────
        Object.defineProperty(navigator, 'languages', { get: () => ['en-US', 'en'] });

        // ── 6. Touch points (headless shows 0) ───────────────────────────────
        Object.defineProperty(navigator, 'maxTouchPoints', { get: () => 1 });

        // ── 7. Hardware fingerprint signals (headless defaults differ from real HW) ──
        // devicePixelRatio: headless returns 1; modern HiDPI displays return 2.
        Object.defineProperty(window, 'devicePixelRatio', { get: () => 2 });
        // hardwareConcurrency: expose 8 logical cores (typical 4-core HT machine).
        Object.defineProperty(navigator, 'hardwareConcurrency', { get: () => 8 });
        // deviceMemory: expose 8 GB hint (headless may return 0 or undefined).
        Object.defineProperty(navigator, 'deviceMemory', { get: () => 8 });

        // ── 8. WebGL renderer / vendor spoofing ──────────────────────────────
        // SwiftShader (used by headless Chromium) exposes "Google SwiftShader" as
        // the UNMASKED_RENDERER_WEBGL string — a well-known bot fingerprint.
        // Override getParameter on both WebGL contexts so those constants return
        // realistic ANGLE/Intel strings instead.
        (function () {
            const _UNMASKED_VENDOR   = 0x9245; // WEBGL_debug_renderer_info
            const _UNMASKED_RENDERER = 0x9246;
            const _VENDOR   = 'Google Inc. (Intel)';
            const _RENDERER = 'ANGLE (Intel, Intel(R) UHD Graphics 620 Direct3D11 vs_5_0 ps_5_0, D3D11)';
            function _patchGetParameter(proto) {
                const _orig = proto.getParameter.bind;
                const _origFn = proto.getParameter;
                proto.getParameter = function getParameter(pname) {
                    if (pname === _UNMASKED_VENDOR)   return _VENDOR;
                    if (pname === _UNMASKED_RENDERER)  return _RENDERER;
                    return _origFn.call(this, pname);
                };
            }
            if (typeof WebGLRenderingContext  !== 'undefined') _patchGetParameter(WebGLRenderingContext.prototype);
            if (typeof WebGL2RenderingContext !== 'undefined') _patchGetParameter(WebGL2RenderingContext.prototype);
        })();

        // ── 9. Remove CDP / Playwright runtime artifacts ──────────────────────
        // Properties injected by Chrome DevTools Protocol that fingerprinters check.
        for (const key of Object.keys(window)) {
            if (key.startsWith('cdc_') || key.startsWith('__playwright') || key.startsWith('__pw_')) {
                try { delete window[key]; } catch (_) {}
            }
        }
    });
    contexts.set(profileId, ctx);
    console.log(`Created new browser context for profile "${profileId}"`);
    return ctx;
}

function getPage(targetId, profileId) {
    if (targetId && pages.has(targetId)) {
        return { page: pages.get(targetId), key: targetId };
    }
    // When no targetId is given, prefer the most-recently-opened tab that
    // belongs to the requested profile to prevent cross-profile contamination.
    if (pages.size > 0) {
        const effectiveProfile = profileId || 'default';
        const profileKey = Array.from(pages.keys())
            .reverse()
            .find(k => tabProfiles.get(k) === effectiveProfile);
        if (profileKey) {
            return { page: pages.get(profileKey), key: profileKey };
        }
        // No tab found for this profile — do NOT fall through to another profile's
        // tab; return null so the caller can decide (create a new tab, or 404).
        return { page: null, key: null };
    }
    return { page: null, key: null };
}

function resolveSelector(selector, element, ref) {
    if (selector) return selector;
    if (element) return element;
    if (ref) return `[data-adk-id="${ref}"]`;
    return null;
}

function sendTargetNotFound(res, action, target) {
    return res.status(404).json({
        error: `${action} target not found`,
        code: 'target_not_found',
        recoverable: true,
        target,
        recovery: 'Take a fresh snapshot and use the current eN ref. Do not retry a stale selector.',
    });
}

function sendActionFailure(res, action, error) {
    const details = error?.message || String(error);
    const invalidSelector = /(?:parsing css selector|unexpected token.*selector|invalid selector)/i.test(details);
    const targetNotActionable = error?.name === 'TimeoutError'
        || /(?:intercepts pointer events|element was detached|not visible|not stable)/i.test(details);

    // Keep Cloud Logging to one useful line. Passing the Error object expands
    // Playwright's call log into hundreds of disconnected error entries.
    console.error(`${action} action error: ${details}`);

    if (invalidSelector) {
        return res.status(400).json({
            error: `${action} selector is invalid`,
            code: 'invalid_selector',
            recoverable: true,
            details,
            recovery: 'Use ref=eN from a fresh snapshot, or pass a valid CSS selector as element.',
        });
    }
    if (targetNotActionable) {
        return res.status(409).json({
            error: `${action} target is not actionable`,
            code: 'target_not_actionable',
            recoverable: true,
            details,
            recovery: 'Take a fresh snapshot. If a modal or overlay is open, dismiss it before retrying with the current eN ref.',
        });
    }
    return res.status(500).json({ error: `${action} action failed`, details });
}

// ── iframe helpers ────────────────────────────────────────────────────────

/**
 * Convert a frame param (ref like "e5", plain name, or CSS selector) to a
 * CSS selector string suitable for page.frameLocator() / page.$().
 */
function resolveFrameSelector(frame) {
    if (!frame) return null;
    // Ref shorthand e.g. "e5" → attribute selector
    if (/^e\d+$/.test(frame)) return `[data-adk-id="${frame}"]`;
    // Plain name (no CSS special chars) → name attribute selector
    if (!/[#.\[\]>:,()]/.test(frame)) return `iframe[name="${frame}"]`;
    // Already a CSS selector — pass through as-is
    return frame;
}

/**
 * Resolve a frame param to a Playwright Frame object so we can call
 * frame.evaluate(), frame.content(), etc.
 * Returns null when the frame cannot be found (caller should fall back to page).
 */
async function resolveFrameObject(page, frame) {
    if (!frame) return null;
    // Fast path: look up by exact name attribute
    const byName = page.frames().find(f => f.name() === frame);
    if (byName) return byName;
    // Slower path: find the <iframe> element by CSS selector then get its Frame
    const frameSelector = resolveFrameSelector(frame);
    if (frameSelector) {
        try {
            const handle = await page.$(frameSelector);
            if (handle) {
                const frameObj = await handle.contentFrame();
                if (frameObj) return frameObj;
            }
        } catch (_) {
            // element not found or cross-origin — fall through
        }
    }
    return null;
}

// ── Network monitoring (with per-tab cap) ────────────────────────────────

function setupNetworkMonitoring(page, targetId) {
    if (!networkRequests.has(targetId)) {
        networkRequests.set(targetId, []);
    }

    page.on('request', request => {
        const requests = networkRequests.get(targetId) || [];
        if (requests.length >= MAX_NETWORK_REQUESTS_PER_TAB) {
            requests.shift();
        }
        requests.push({
            id: `req_${Date.now()}_${Math.random().toString(36).substr(2, 9)}`,
            url: request.url(),
            method: request.method(),
            resourceType: request.resourceType(),
            headers: request.headers(),
            postData: request.postData(),
            timestamp: new Date().toISOString(),
            status: 'pending'
        });
        networkRequests.set(targetId, requests);
    });

    page.on('response', async response => {
        const requests = networkRequests.get(targetId) || [];
        const request = response.request();

        const reqIndex = requests.findIndex(r =>
            r.url === request.url() &&
            r.method === request.method() &&
            r.status === 'pending'
        );

        if (reqIndex !== -1) {
            requests[reqIndex].status = 'completed';
            requests[reqIndex].statusCode = response.status();
            requests[reqIndex].statusText = response.statusText();
            requests[reqIndex].responseHeaders = response.headers();

            try {
                const serverTiming = await response.serverAddr();
                const timing = await response.request().timing();
                requests[reqIndex].serverAddr = serverTiming;
                requests[reqIndex].timing = timing;
            } catch (_) {
                requests[reqIndex].timing = null;
            }
        }

        networkRequests.set(targetId, requests);
    });

    page.on('requestfailed', request => {
        const requests = networkRequests.get(targetId) || [];

        const reqIndex = requests.findIndex(r =>
            r.url === request.url() &&
            r.method === request.method() &&
            r.status === 'pending'
        );

        if (reqIndex !== -1) {
            requests[reqIndex].status = 'failed';
            requests[reqIndex].failureText = request.failure()?.errorText || 'Unknown error';
        }

        networkRequests.set(targetId, requests);
    });
}

// ── Console message capture ──────────────────────────────────────────────

function setupConsoleMonitoring(page, targetId) {
    if (!consoleMessages.has(targetId)) {
        consoleMessages.set(targetId, []);
    }

    page.on('console', msg => {
        const messages = consoleMessages.get(targetId) || [];
        if (messages.length >= MAX_NETWORK_REQUESTS_PER_TAB) {
            messages.shift();
        }
        messages.push({
            type: msg.type(),
            text: msg.text(),
            timestamp: new Date().toISOString(),
            location: msg.location(),
        });
        consoleMessages.set(targetId, messages);
    });

    page.on('pageerror', error => {
        const messages = consoleMessages.get(targetId) || [];
        if (messages.length >= MAX_NETWORK_REQUESTS_PER_TAB) {
            messages.shift();
        }
        messages.push({
            type: 'error',
            text: error.message,
            timestamp: new Date().toISOString(),
            location: null,
        });
        consoleMessages.set(targetId, messages);
    });
}

// ── Page factory ─────────────────────────────────────────────────────────

/**
 * Registers a Playwright Page under a stable targetId and wires up the
 * per-tab bookkeeping (network/console capture, close/crash cleanup, and
 * popup tracking). Idempotent — if `page` is already registered (e.g. the
 * `popup` listener below races with the caller that opened it), the existing
 * targetId is returned instead of double-registering.
 *
 * Crucially, every registered page also listens for its own 'popup' event —
 * fired by Playwright for ANY new page it opens, whether via `window.open()`,
 * a `target="_blank"` link, or a JS-triggered new window. Without this, tabs
 * opened that way never get a targetId, are invisible to GET /tabs, and a
 * click that opens one looks like a no-op (the original tab's URL/DOM never
 * changes).
 */
function registerPage(page, profileId, targetId) {
    const existing = pageTargetIds.get(page);
    if (existing) return existing;

    const id = targetId || `tab_${Date.now()}_${++_tabCounter}`;
    pageTargetIds.set(page, id);
    pages.set(id, page);
    tabProfiles.set(id, profileId);
    touchTab(id);
    setupNetworkMonitoring(page, id);
    setupConsoleMonitoring(page, id);
    page.on('close', () => cleanupTab(id));
    page.on('crash', () => cleanupTab(id));
    page.on('popup', (popup) => registerPage(popup, profileId));

    return id;
}

async function createPage(url, profileId = 'default', viewport = null) {
    await initBrowser();
    const ctx = await getOrCreateContext(profileId, viewport);
    const page = await ctx.newPage();
    // Existing contexts keep their creation-time viewport; override per tab when asked.
    if (viewport) {
        await applyViewport(page, viewport);
    }
    const targetId = registerPage(page, profileId);

    if (url) {
        const MAX_NAV_RETRIES = 3;
        const NAV_RETRY_DELAY_MS = 3000;
        let lastError = null;

        for (let attempt = 1; attempt <= MAX_NAV_RETRIES; attempt++) {
            await page.goto(url, {
                waitUntil: 'domcontentloaded',
                timeout: 60000
            });

            if (!page.url().startsWith('chrome-error://')) {
                lastError = null;
                break;
            }

            lastError = `Navigation failed — the browser landed on an error page (${page.url()}). ` +
                'DNS resolution or the network connection likely failed.';

            if (attempt < MAX_NAV_RETRIES) {
                console.warn(`createPage: navigation to ${url} landed on error page (attempt ${attempt}/${MAX_NAV_RETRIES}), retrying in ${NAV_RETRY_DELAY_MS}ms...`);
                await new Promise(resolve => setTimeout(resolve, NAV_RETRY_DELAY_MS));
            }
        }

        if (lastError) {
            throw new Error(lastError);
        }
    }

    return { page, targetId };
}

function cleanupTab(targetId) {
    pages.delete(targetId);
    tabProfiles.delete(targetId);
    networkRequests.delete(targetId);
    consoleMessages.delete(targetId);
    dialogHandlers.delete(targetId);
    tabLastActivity.delete(targetId);
}

// ── Evaluate with timeout ────────────────────────────────────────────────

function wrapEvaluateFn(fn) {
    const trimmed = String(fn).trim().replace(/;+\s*$/, '');
    // Already invoked: (() => { ... })() or (function(){...})()
    if (/^\([\s\S]*\)\s*\(\s*\)\s*$/.test(trimmed)) {
        return trimmed;
    }
    // Defined IIFE but not called — previously wrapped as
    // (() => { (() => { ... }) })() which returns undefined (4-byte "null" savePath).
    if (/^\(\s*(?:async\s+)?(?:function\b|\([^)]*\)\s*=>)/.test(trimmed)) {
        return `${trimmed}()`;
    }
    const isFunctionExpression =
        /^(?:async\s+)?function\b/.test(trimmed) ||
        /^(?:async\s+)?\([^)]*\)\s*=>/.test(trimmed) ||
        trimmed.startsWith('() =>') ||
        trimmed.startsWith('async () =>');
    if (isFunctionExpression) {
        return `(${trimmed})()`;
    }
    return `(() => { ${fn} })()`;
}

async function evaluateWithTimeout(page, code, timeoutMs = EVALUATE_TIMEOUT_MS) {
    return Promise.race([
        page.evaluate(code),
        new Promise((_, reject) =>
            setTimeout(() => reject(new Error(
                `page.evaluate() timed out after ${timeoutMs}ms — the script may contain an infinite loop`
            )), timeoutMs)
        ),
    ]);
}

function axeVendorPath(filename) {
    const envKey = filename === 'axe.min.js' ? 'AXE_MIN_PATH' : 'AXE_RUN_PATH';
    return process.env[envKey] || path.join(__dirname, 'vendor', filename);
}

async function runAxeScan(evalCtx) {
    const axePath = axeVendorPath('axe.min.js');
    const runPath = axeVendorPath('axe-run.js');
    if (!fs.existsSync(axePath) || !fs.existsSync(runPath)) {
        throw new Error(`axe vendor files missing (${axePath})`);
    }
    await evalCtx.addScriptTag({ path: axePath });
    const runFn = fs.readFileSync(runPath, 'utf8');
    return evaluateWithTimeout(evalCtx, wrapEvaluateFn(runFn));
}

// ── Visible-ref resolution ───────────────────────────────────────────────

async function getVisibleRefIndex(page, ref) {
    if (!ref || typeof ref !== 'string') return 0;
    const safeRef = ref.replace(/"/g, '');
    return page.evaluate((adkRef) => {
        const sel = '[data-adk-id="' + adkRef + '"]';
        const els = document.querySelectorAll(sel);
        if (els.length <= 1) return 0;
        for (let i = 0; i < els.length; i++) {
            const el = els[i];
            const r = el.getBoundingClientRect();
            if (r.width <= 0 || r.height <= 0) continue;
            const style = window.getComputedStyle(el);
            if (style.visibility === 'hidden' || style.display === 'none' || parseFloat(style.opacity) === 0) continue;
            const docEl = document.documentElement;
            const inView = r.top < docEl.clientHeight && r.bottom > 0 && r.left < docEl.clientWidth && r.right > 0;
            if (inView) return i;
        }
        return 0;
    }, safeRef);
}

// Given a locator that may match multiple elements, return the first one that
// is actually visible (falling back to .first() if none report visible).
// Used for plain CSS/text selectors, which Playwright resolves in strict mode
// and throws on immediately if they match more than one element — e.g. a nav
// link duplicated in desktop/mobile menus or a footer.
// ponytail: "first visible" is a heuristic, not a semantic match — if several
// duplicates are all visible at once it may pick the wrong one. Upgrade path:
// callers should pass `ref` (from a snapshot) for precise targeting instead.
async function pickFirstVisibleLocator(locator, count) {
    for (let i = 0; i < count; i++) {
        const candidate = locator.nth(i);
        try {
            if (await candidate.isVisible()) return candidate;
        } catch (_) { /* ponytail: treat as not visible, keep scanning */ }
    }
    return locator.first();
}

async function getLocator(page, selector, element, ref, frame = null) {
    const target = resolveSelector(selector, element, ref);
    if (!target) return { locator: null, selector: null };

    // When a frame is specified, scope the locator to that iframe context.
    // page.frameLocator() returns a FrameLocator whose .locator() produces a
    // regular Locator that Playwright routes into the frame automatically.
    const context = frame ? page.frameLocator(resolveFrameSelector(frame)) : page;
    let locator = context.locator(target);

    const count = await locator.count();
    if (count === 0) {
        return { locator: null, selector: target };
    }

    if (ref && !frame) {
        // document.querySelectorAll inside getVisibleRefIndex targets the main
        // DOM, so this precise in-viewport disambiguation only applies at the
        // top-level page context.
        const visibleIndex = await getVisibleRefIndex(page, ref);
        if (count > 1) {
            console.log(`  Ref "${ref}" matches ${count} elements; using visible index ${visibleIndex}`);
            locator = locator.nth(visibleIndex);
        }
    } else if (!ref) {
        if (count > 1) {
            console.log(`  Selector "${target}" matches ${count} elements; using first visible match`);
            locator = await pickFirstVisibleLocator(locator, count);
        }
    }
    return { locator, selector: target };
}

// Flutter CanvasKit paints and hit-tests controls on its canvas. The
// <flt-semantics> tree is an accessibility projection, so Locator.click() on a
// semantic button either times out because the canvas intercepts the pointer
// or dispatches an event that Flutter's gesture system never receives. For a
// visible semantic control, use its DOM rect solely as a coordinate source and
// deliver a real pointer event to the canvas instead.
async function getFlutterSemanticControl(page, locator, frame = null) {
    if (frame) return null;

    const hasFlutterSurface =
        (await page.locator('flt-glass-pane, flutter-view').count()) > 0;
    if (!hasFlutterSurface) return null;

    try {
        const details = await locator.evaluate((node) => {
            const semantics = node.closest('flt-semantics');
            if (!semantics) return null;
            return {
                role: (semantics.getAttribute('role') || '').toLowerCase(),
                ariaDisabled: semantics.getAttribute('aria-disabled') === 'true',
            };
        });
        const interactiveRoles = new Set([
            'button', 'checkbox', 'link', 'menuitem', 'option', 'radio',
            'switch', 'tab',
        ]);
        return details && !details.ariaDisabled && interactiveRoles.has(details.role)
            ? details
            : null;
    } catch (_) {
        // Treat locator inspection failures as a normal DOM interaction. The
        // ordinary click path will return its actionable error to the caller.
        return null;
    }
}

// ── Idle tab auto-cleanup ────────────────────────────────────────────────

async function sweepIdleTabs() {
    const now = Date.now();
    const idle = [];
    for (const [targetId, lastActivity] of tabLastActivity.entries()) {
        if (now - lastActivity >= TAB_IDLE_TIMEOUT_MS) {
            idle.push({ targetId, idleMs: now - lastActivity });
        }
    }
    for (const { targetId, idleMs } of idle) {
        const page = pages.get(targetId);
        if (page) {
            try { await page.close(); } catch (_) {}
        }
        cleanupTab(targetId);
        console.log(`Auto-closed idle tab ${targetId} (idle for ${Math.round(idleMs / 60000)} min)`);
    }
    if (idle.length > 0) {
        console.log(`Idle tab sweep: closed ${idle.length} tab(s)`);
    }
}

// ═════════════════════════════════════════════════════════════════════════
// ROUTES
// ═════════════════════════════════════════════════════════════════════════

// Status
app.get('/', async (req, res) => {
    try {
        await initBrowser();
        res.json({
            status: 'ok',
            browser: 'chromium',
            running: browser !== null && browser.isConnected(),
            tabs: pages.size,
            profiles: Array.from(contexts.keys()),
            idleTimeoutMs: TAB_IDLE_TIMEOUT_MS,
        });
    } catch (error) {
        console.error('Error in status endpoint:', error);
        res.status(500).json({ error: error.message });
    }
});

// Start browser
app.post('/start', async (req, res) => {
    try {
        await initBrowser();
        const profileId = getProfile(req);
        const viewport = parseViewportSize(req.body);
        // Agents pass width/height on start to seed a mobile/desktop profile.
        // If the profile already exists at the default size, rebuild it so the
        // requested viewport becomes the context default for new tabs.
        if (viewport && contexts.has(profileId)) {
            const tabsToClose = Array.from(tabProfiles.entries())
                .filter(([, pid]) => pid === profileId)
                .map(([tid]) => tid);
            for (const tid of tabsToClose) {
                const page = pages.get(tid);
                if (page) {
                    try { await page.close(); } catch (_) { /* ignore */ }
                }
                cleanupTab(tid);
            }
            try { await contexts.get(profileId).close(); } catch (_) { /* ignore */ }
            contexts.delete(profileId);
            console.log(
                `Recreating profile "${profileId}" at ${viewport.width}x${viewport.height}`
            );
        }
        await getOrCreateContext(profileId, viewport);
        res.json({
            status: 'ok',
            message: 'Browser started',
            profile: profileId,
            ...(viewport ? { viewport } : {}),
        });
    } catch (error) {
        res.status(500).json({ error: error.message });
    }
});

// Stop browser (or just a single profile context if ?profile= is given)
app.post('/stop', async (req, res) => {
    try {
        const profileId = (req.query.profile || '').trim() || null;

        if (profileId) {
            // Tear down only the requested profile context
            if (!contexts.has(profileId)) {
                return res.status(404).json({ error: `Profile "${profileId}" not found` });
            }

            const tabsToClose = Array.from(tabProfiles.entries())
                .filter(([, pid]) => pid === profileId)
                .map(([tid]) => tid);

            for (const tid of tabsToClose) {
                const page = pages.get(tid);
                if (page) {
                    try { await page.close(); } catch (_) { }
                }
                cleanupTab(tid);
            }

            const ctx = contexts.get(profileId);
            try { await ctx.close(); } catch (_) { }
            contexts.delete(profileId);

            console.log(`Profile "${profileId}" stopped (${tabsToClose.length} tab(s) removed)`);
            res.json({ status: 'ok', message: `Profile "${profileId}" stopped` });
        } else {
            // Tear down everything
            if (browser) {
                await browser.close();
                browser = null;
            }
            clearBrowserState();
            res.json({ status: 'ok', message: 'Browser stopped' });
        }
    } catch (error) {
        res.status(500).json({ error: error.message });
    }
});

// Get tabs (with async title resolution, optionally filtered by profile)
app.get('/tabs', async (req, res) => {
    try {
        await initBrowser();
        const profileFilter = (req.query.profile || '').trim() || null;
        const entries = Array.from(pages.entries());
        const tabs = await Promise.all(
            entries
                .filter(([id]) => !profileFilter || tabProfiles.get(id) === profileFilter)
                .map(async ([id, page]) => {
                    let title = '';
                    try { title = await page.title(); } catch (_) { }
                    return { targetId: id, url: page.url(), title, profile: tabProfiles.get(id) || 'default' };
                })
        );
        res.json({ tabs });
    } catch (error) {
        res.status(500).json({ error: error.message });
    }
});

// Open new tab
app.post('/tabs/open', async (req, res) => {
    try {
        const { url } = req.body || {};
        const profileId = getProfile(req);
        const viewport = parseViewportSize(req.body);
        const { page, targetId } = await createPage(url, profileId, viewport);
        res.json({
            targetId,
            url: page.url(),
            title: await page.title(),
            profile: profileId,
            viewport: page.viewportSize(),
        });
    } catch (error) {
        res.status(500).json({ error: error.message });
    }
});

// Focus tab
app.post('/tabs/focus', async (req, res) => {
    try {
        const { targetId } = req.body;
        if (!targetId || !pages.has(targetId)) {
            return res.status(404).json({ error: 'Tab not found' });
        }
        const page = pages.get(targetId);
        await page.bringToFront();
        touchTab(targetId);
        res.json({ ok: true, targetId });
    } catch (error) {
        res.status(500).json({ error: error.message });
    }
});

// Close tab
app.delete('/tabs/:targetId', async (req, res) => {
    try {
        const { targetId } = req.params;
        const page = pages.get(targetId);

        if (page) {
            await page.close();
            cleanupTab(targetId);
            res.json({ ok: true });
        } else {
            res.status(404).json({ error: 'Tab not found' });
        }
    } catch (error) {
        res.status(500).json({ error: error.message });
    }
});

// Navigate
app.post('/navigate', async (req, res) => {
    try {
        const { url, targetId } = req.body;
        const profileId = getProfile(req);
        let page;
        let resolvedTargetId;

        if (targetId && pages.has(targetId)) {
            page = pages.get(targetId);
            resolvedTargetId = targetId;
        } else {
            const { page: found, key } = getPage(null, profileId);
            if (found) {
                page = found;
                resolvedTargetId = key;
            } else {
                const created = await createPage(null, profileId);
                page = created.page;
                resolvedTargetId = created.targetId;
            }
        }

        touchTab(resolvedTargetId);

        const MAX_NAV_RETRIES = 3;
        const NAV_RETRY_DELAY_MS = 3000;
        let resultUrl = null;

        for (let attempt = 1; attempt <= MAX_NAV_RETRIES; attempt++) {
            await page.goto(url, {
                waitUntil: 'domcontentloaded',
                timeout: 60000
            });

            resultUrl = page.url();
            if (!resultUrl.startsWith('chrome-error://')) break;

            if (attempt < MAX_NAV_RETRIES) {
                console.warn(`/navigate: landed on error page (attempt ${attempt}/${MAX_NAV_RETRIES}), retrying in ${NAV_RETRY_DELAY_MS}ms...`);
                await new Promise(resolve => setTimeout(resolve, NAV_RETRY_DELAY_MS));
            }
        }

        if (resultUrl.startsWith('chrome-error://')) {
            return res.status(502).json({
                error: `Navigation failed — the browser landed on an error page (${resultUrl}). ` +
                       'This typically means DNS resolution or the network connection failed.',
                targetId: resolvedTargetId,
            });
        }

        res.json({
            targetId: resolvedTargetId,
            url: resultUrl,
            title: await page.title()
        });
    } catch (error) {
        res.status(500).json({ error: error.message });
    }
});

// Take screenshot
app.post('/screenshot', async (req, res) => {
    try {
        const { targetId, fullPage = false, type = 'png' } = req.body;
        const profileId = getProfile(req);
        let page;
        let resolvedTargetId;

        if (targetId && pages.has(targetId)) {
            page = pages.get(targetId);
            resolvedTargetId = targetId;
        } else {
            const { page: found, key } = getPage(null, profileId);
            page = found;
            resolvedTargetId = key;
        }

        if (!page) {
            return res.status(404).json({ error: 'No active tabs' });
        }

        touchTab(resolvedTargetId);
        // scale:'css' → 1 device pixel per CSS px so image width/height match
        // the viewport (not 2x from HiDPI / spoofed devicePixelRatio).
        const viewport = page.viewportSize();
        const screenshot = await page.screenshot({ fullPage, type, scale: 'css' });
        const currentUrl = page.url();
        const accept = String(req.headers.accept || '');
        if (accept.includes('application/json')) {
            res.json({
                image: screenshot.toString('base64'),
                type: `image/${type}`,
                url: currentUrl,
                error_page: currentUrl.startsWith('chrome-error://'),
                viewport: viewport || null,
            });
            return;
        }
        res.setHeader('Content-Type', `image/${type}`);
        res.setHeader('X-Page-Url', currentUrl);
        res.setHeader('X-Error-Page', currentUrl.startsWith('chrome-error://') ? '1' : '0');
        if (viewport) {
            res.setHeader('X-Viewport-Width', String(viewport.width || ''));
            res.setHeader('X-Viewport-Height', String(viewport.height || ''));
        }
        res.send(screenshot);
    } catch (error) {
        res.status(500).json({ error: error.message });
    }
});

// Get snapshot (with optional labeling for refs)
app.get('/snapshot', async (req, res) => {
    try {
        const { targetId, labels, format, frame } = req.query;
        const { page, key: pageKey } = getPage(targetId, getProfile(req));

        if (!page) {
            return res.status(404).json({ error: 'No active tabs' });
        }

        touchTab(pageKey);

        // Let a page that is mid-navigation settle when possible, but do not
        // turn a timeout into a snapshot-server 500. We make one subsequent
        // attempt against its current DOM; callers can decide what to do from
        // the returned snapshot rather than paying for a hidden retry.
        try {
            await page.waitForLoadState('domcontentloaded', { timeout: 8000 });
        } catch (error) {
            console.warn(`snapshot load state unavailable: ${error.message}`);
        }
        if (page.isClosed()) {
            return res.status(404).json({ error: 'The requested tab was closed' });
        }

        // Resolve to a Frame object when a frame param is supplied so that
        // data-adk-id injection and content retrieval target the iframe DOM.
        const frameObj = frame ? await resolveFrameObject(page, frame) : null;

        // If the caller asked for a specific frame but it could not be found,
        // return a clear error rather than silently falling back to the main
        // page (which would return the wrong HTML to the Python layer).
        if (frame && !frameObj) {
            return res.status(404).json({
                error: `Frame not found: "${frame}". The iframe may not have loaded yet, or the selector/name is incorrect. Try again after the iframe has finished loading.`
            });
        }

        // Shared list of selectors for element ref injection. Include iframe so
        // frame containers always get a stable data-adk-id for frame mapping.
        const interactiveSelectors = [
            'a[href]', 'button', 'input', 'select', 'textarea',
            '[role="button"]', '[role="link"]', '[role="tab"]',
            '[role="menuitem"]', '[onclick]', '[tabindex]', 'iframe'
        ];

        // Helper: inject data-adk-id refs into a frame context starting at the
        // given counter value. Returns the new maximum counter after injection.
        async function injectRefsIntoContext(ctx, startCounter) {
            await ctx.evaluate(({ start, selectors }) => {
                let counter = start;
                document.querySelectorAll('[data-adk-id]').forEach(el => {
                    const m = (el.getAttribute('data-adk-id') || '').match(/^e(\d+)$/);
                    if (m) counter = Math.max(counter, parseInt(m[1]) + 1);
                });
                selectors.forEach(selector => {
                    document.querySelectorAll(selector).forEach(el => {
                        if (!el.hasAttribute('data-adk-id')) {
                            el.setAttribute('data-adk-id', `e${counter++}`);
                        }
                    });
                });
            }, { start: startCounter, selectors: interactiveSelectors });

            return ctx.evaluate(() => {
                let max = 0;
                document.querySelectorAll('[data-adk-id]').forEach(el => {
                    const m = (el.getAttribute('data-adk-id') || '').match(/^e(\d+)$/);
                    if (m) max = Math.max(max, parseInt(m[1]) + 1);
                });
                return max;
            });
        }

        // Inject data-adk-id refs when labeling is requested. ``format=refs``
        // is intentionally a small, side-effect-only response used by the
        // Python tool before its one HTML evaluate call. It avoids serialising
        // every child frame just to obtain refs for the main document.
        if (labels === 'true' || format === 'ai' || format === 'refs') {
            try {
                if (frameObj) {
                    // Inject into the explicitly requested iframe, offset above the main page.
                    const pageMaxCounter = await page.evaluate(() => {
                        let max = 0;
                        document.querySelectorAll('[data-adk-id]').forEach(el => {
                            const m = (el.getAttribute('data-adk-id') || '').match(/^e(\d+)$/);
                            if (m) max = Math.max(max, parseInt(m[1]) + 1);
                        });
                        return max;
                    });
                    await injectRefsIntoContext(frameObj, pageMaxCounter);
                } else {
                    // Inject into the main page DOM first.
                    await injectRefsIntoContext(page, 0);
                }
            } catch (error) {
                // A redirect can destroy the execution context between the
                // load-state check and this single injection attempt. Return a
                // usable response so the caller can still take its HTML read.
                console.warn(`snapshot ref injection unavailable: ${error.message}`);
                return res.json({
                    ok: true,
                    refsInjected: false,
                    warning: 'The page changed while refs were being injected.',
                    format: 'refs',
                    frames: [],
                });
            }
        }

        if (format === 'refs') {
            return res.json({
                ok: true,
                refsInjected: true,
                format: 'refs',
                frames: [],
            });
        }

        // Always collect child frame snapshots for top-level requests, regardless
        // of format.  Refs are injected into each child frame (offset above whatever
        // the main page already has) so that every interactive element gets a unique,
        // stable ref across the full page tree.
        const framesData = [];
        if (!frameObj) {
            // Start the child frame counter above the highest ref on the main page.
            let maxCounter = await page.evaluate(() => {
                let max = 0;
                document.querySelectorAll('[data-adk-id]').forEach(el => {
                    const m = (el.getAttribute('data-adk-id') || '').match(/^e(\d+)$/);
                    if (m) max = Math.max(max, parseInt(m[1]) + 1);
                });
                return max;
            });

            const childFrames = page.frames().filter(f => f !== page.mainFrame());
            for (let i = 0; i < childFrames.length; i++) {
                const childFrame = childFrames[i];
                try {
                    maxCounter = await injectRefsIntoContext(childFrame, maxCounter);

                    // Resolve this frame's owning <iframe> element directly.
                    // This is robust for nested frames and avoids relying on
                    // querySelectorAll('iframe') index ordering.
                    const iframeElementHandle = await childFrame.frameElement();
                    const iframeRef = iframeElementHandle
                        ? await iframeElementHandle.evaluate((el) => el.getAttribute('data-adk-id'))
                        : null;

                    await childFrame.evaluate(() => {
                        for (const el of document.querySelectorAll(':not([data-adk-id])')) {
                            if (!el.checkVisibility()) {
                                el.setAttribute('data-adk-hidden', 'true');
                            }
                        }
                    });
                    const frameHtml = await childFrame.content();
                    await childFrame.evaluate(() => {
                        for (const el of document.querySelectorAll('[data-adk-hidden]')) {
                            el.removeAttribute('data-adk-hidden');
                        }
                    });
                    framesData.push({
                        iframeRef,
                        url: childFrame.url(),
                        html: frameHtml,
                    });
                } catch (_) {
                    // Frame is detached, navigating, or otherwise inaccessible — skip.
                }
            }
        }

        // When a frame is requested return the iframe's HTML/title/url rather
        // than the full host-page content.

        // Mark elements that are hidden via computed styles (including external
        // stylesheet classes like Google's minified helpers) before serialising
        // so downstream HTML sanitisation can strip them unconditionally.
        // checkVisibility() is a native Chrome 105+ API that checks display:none /
        // visibility:hidden / content-visibility:hidden by walking the ancestor
        // chain in the engine — far cheaper than calling getComputedStyle(el) on
        // every element from JS, which forces a full style recalculation per call.
        // :not([data-adk-id]) skips already-labelled interactive elements (they
        // are visible by definition) to further reduce the element count.
        const targetCtx = frameObj ?? page;
        await targetCtx.evaluate(() => {
            for (const el of document.querySelectorAll(':not([data-adk-id])')) {
                if (!el.checkVisibility()) {
                    el.setAttribute('data-adk-hidden', 'true');
                }
            }
        });
        const content = frameObj ? await frameObj.content() : await page.content();
        // Restore the live DOM — attributes were only needed for serialisation.
        await targetCtx.evaluate(() => {
            for (const el of document.querySelectorAll('[data-adk-hidden]')) {
                el.removeAttribute('data-adk-hidden');
            }
        });

        const title = frameObj ? await frameObj.title() : await page.title();
        const url = frameObj ? frameObj.url() : page.url();

        res.json({ snapshot: content, content, title, url, format: format || 'html', frames: framesData });
    } catch (error) {
        res.status(500).json({ error: error.message });
    }
});

// Save page as PDF
app.post('/pdf', async (req, res) => {
    try {
        const { targetId } = req.body || {};
        const { page, key: pageKey } = getPage(targetId, getProfile(req));

        if (!page) {
            return res.status(404).json({ error: 'No active tabs' });
        }

        touchTab(pageKey);

        const pdf = await page.pdf({ format: 'A4', printBackground: true });
        res.setHeader('Content-Type', 'application/pdf');
        res.send(Buffer.from(pdf));
    } catch (error) {
        res.status(500).json({ error: error.message });
    }
});

// Arm file chooser for file upload
app.post('/hooks/file-chooser', async (req, res) => {
    try {
        const { paths, files, ref, inputRef, element, targetId, timeoutMs } = req.body;
        const uploadEntries = Array.isArray(files) ? files : [];
        const pathList = Array.isArray(paths) ? paths : [];
        if (uploadEntries.length === 0 && pathList.length === 0) {
            return res.status(400).json({ error: 'paths or files (non-empty) is required' });
        }

        const { page } = getPage(targetId, getProfile(req));
        if (!page) {
            return res.status(404).json({ error: 'No active tabs' });
        }

        touchTab(targetId);
        const timeout = Math.min(timeoutMs || DEFAULT_ACTION_TIMEOUT_MS, DEFAULT_ACTION_TIMEOUT_MS * 2);
        const clickRef = ref || inputRef;

        const [fileChooser] = await Promise.all([
            page.waitForEvent('filechooser', { timeout }),
            (async () => {
                if (clickRef) {
                    const { locator } = await getLocator(page, null, element, clickRef);
                    if (locator) {
                        await locator.click({ timeout });
                        return;
                    }
                }
                if (element) {
                    await page.locator(element).click({ timeout });
                }
            })(),
        ]);

        const resolvedPaths = [];
        if (uploadEntries.length) {
            const tmpRoot = fs.mkdtempSync(path.join(require('os').tmpdir(), 'conductor-upload-'));
            for (const entry of uploadEntries) {
                const name = path.basename(String(entry.name || 'upload.bin')).replace(/[^\w.\-]/g, '_');
                const dest = path.join(tmpRoot, name || 'upload.bin');
                fs.writeFileSync(dest, Buffer.from(String(entry.contentBase64 || ''), 'base64'));
                resolvedPaths.push(dest);
            }
        }
        const chosen = resolvedPaths.length ? resolvedPaths : pathList;
        await fileChooser.setFiles(chosen);
        res.json({ ok: true, files: chosen });
    } catch (error) {
        res.status(500).json({ error: error.message });
    }
});

// Arm dialog handler (call BEFORE triggering the dialog)
app.post('/hooks/dialog', async (req, res) => {
    try {
        const { accept, promptText, targetId, timeoutMs } = req.body;
        const { page, key } = getPage(targetId, getProfile(req));

        if (!page) {
            return res.status(404).json({ error: 'No active tabs' });
        }

        touchTab(key);
        const timeout = Math.min(timeoutMs || DEFAULT_ACTION_TIMEOUT_MS, DEFAULT_ACTION_TIMEOUT_MS * 2);
        const pageKey = key;

        const existing = dialogHandlers.get(pageKey);
        if (existing) {
            page.removeListener('dialog', existing);
            dialogHandlers.delete(pageKey);
        }

        const handled = new Promise((resolve, reject) => {
            const timer = setTimeout(() => {
                page.removeListener('dialog', handler);
                dialogHandlers.delete(pageKey);
                reject(new Error(`No dialog appeared within ${timeout}ms`));
            }, timeout);

            async function handler(dialog) {
                clearTimeout(timer);
                dialogHandlers.delete(pageKey);
                try {
                    const info = { type: dialog.type(), message: dialog.message(), defaultValue: dialog.defaultValue() };
                    if (accept) {
                        await dialog.accept(promptText != null ? promptText : undefined);
                    } else {
                        await dialog.dismiss();
                    }
                    resolve(info);
                } catch (e) {
                    reject(e);
                }
            }
            dialogHandlers.set(pageKey, handler);
            page.on('dialog', handler);
        });

        const info = await handled;
        res.json({ ok: true, accepted: !!accept, ...info });
    } catch (error) {
        res.status(500).json({ error: error.message });
    }
});

// ── Generic action endpoint ──────────────────────────────────────────────

app.post('/act', async (req, res) => {
    try {
        const { kind, targetId, frame, fn, text, selector, ref, element, x, y, button, clickCount, delay, ...params } = req.body;

        // Single structured line instead of ~10 console.log calls per request —
        // each line becomes its own disconnected entry in Cloud Logging otherwise.
        console.log(JSON.stringify({
            event: 'act_request',
            kind,
            targetId: targetId || null,
            frame: frame || null,
            selector: selector || null,
            element: element || null,
            ref: ref || null,
            profile: req.query.profile || null,
            availableTabs: Array.from(pages.keys()),
        }));

        const { page, key: pageKey } = getPage(targetId, getProfile(req));
        if (!page) {
            console.error('No active tabs available');
            return res.status(404).json({ error: 'No active tabs' });
        }

        touchTab(pageKey);

        // Resolve frame object once for actions that need evaluate() or
        // waitForSelector() in the frame context (evaluate, scroll, wait).
        // Locator-based actions use getLocator()'s frame parameter instead,
        // which routes through page.frameLocator() without needing a Frame obj.
        const frameObj = frame ? await resolveFrameObject(page, frame) : null;

        // If the caller targeted a specific frame but it cannot be resolved,
        // fail fast so the caller gets a clear error rather than silently
        // receiving main-page results (which would be the wrong context).
        if (frame && !frameObj && kind !== 'close' && kind !== 'back') {
            return res.status(404).json({
                error: `Frame not found: "${frame}". The iframe may not have loaded yet, or the selector/name is incorrect.`
            });
        }

        switch (kind) {
            case 'close': {
                // pageKey was already resolved by getPage() above — use it directly
                // so the correct profile's tab is closed even when targetId is absent.
                if (page) {
                    await page.close();
                    cleanupTab(pageKey);
                }
                res.json({ ok: true });
                break;
            }

            case 'back': {
                try {
                    await page.goBack({ waitUntil: 'domcontentloaded', timeout: DEFAULT_ACTION_TIMEOUT_MS * 2 });
                    res.json({ ok: true, url: page.url() });
                } catch (backError) {
                    console.error('Back action error:', backError);
                    res.status(500).json({ error: 'Back action failed', details: backError.message });
                }
                break;
            }

            case 'evaluate': {
                if (!fn) {
                    return res.status(400).json({ error: 'fn (function) is required for evaluate' });
                }

                try {
                    const evalCode = wrapEvaluateFn(fn);

                    // When a frame is specified run the script inside the iframe's
                    // JavaScript context so document/window refer to the frame.
                    const evalCtx = frameObj || page;
                    // Wait for any in-progress navigation to settle before evaluating.
                    // Without this, page.evaluate() throws "Execution context was destroyed"
                    // when the page is mid-redirect (same guard used by /snapshot at line 799).
                    await page.waitForLoadState('domcontentloaded', { timeout: 8000 });
                    console.log(`  Evaluating JavaScript${frame ? ` in frame: ${frame}` : ''}`);
                    const result = await evaluateWithTimeout(evalCtx, evalCode);
                    console.log(`  Evaluation successful`);
                    res.json({ ok: true, result });
                } catch (evalError) {
                    console.error('JavaScript evaluation error:', evalError);
                    res.status(500).json({
                        error: 'JavaScript evaluation failed',
                        details: evalError.message
                    });
                }
                break;
            }

            case 'axe_scan': {
                try {
                    const evalCtx = frameObj || page;
                    await page.waitForLoadState('domcontentloaded', { timeout: 8000 });
                    console.log(`  Running in-page axe-core${frame ? ` in frame: ${frame}` : ''}`);
                    const result = await runAxeScan(evalCtx);
                    res.json({ ok: true, result });
                } catch (axeError) {
                    console.error('axe_scan error:', axeError);
                    res.status(500).json({
                        error: 'axe_scan failed',
                        details: axeError.message,
                    });
                }
                break;
            }

            case 'type': {
                if (!text) {
                    return res.status(400).json({ error: 'text is required for type action' });
                }
                const typeTimeout = DEFAULT_ACTION_TIMEOUT_MS;
                const waitAfterMs = Math.min(parseInt(params.waitAfterMs) || 0, 5000);
                const hasTarget = Boolean(selector || element || ref);
                try {
                    const { locator, selector: targetSelector } = await getLocator(page, selector, element, ref, frame);
                    if (locator) {
                        await locator.scrollIntoViewIfNeeded({ timeout: typeTimeout });
                        await locator.fill(text, { timeout: typeTimeout });
                        console.log(`  Typed into: ${targetSelector}`);
                    } else if (hasTarget) {
                        return sendTargetNotFound(res, 'Type', targetSelector);
                    } else {
                        await page.keyboard.type(text, { delay: delay || 0 });
                    }
                    if (waitAfterMs > 0) {
                        await new Promise(resolve => setTimeout(resolve, waitAfterMs));
                    }
                    res.json({ ok: true, text });
                } catch (typeError) {
                    sendActionFailure(res, 'Type', typeError);
                }
                break;
            }

            case 'click': {
                try {
                    const hasX = x !== undefined && x !== null;
                    const hasY = y !== undefined && y !== null;
                    if (hasX !== hasY) {
                        return res.status(400).json({ error: 'x and y must be provided together for a coordinate click' });
                    }

                    const coordinateClick = hasX && hasY;
                    const clickX = Number(x);
                    const clickY = Number(y);
                    if (coordinateClick && (!Number.isFinite(clickX) || !Number.isFinite(clickY) || clickX < 0 || clickY < 0)) {
                        return res.status(400).json({ error: 'x and y must be finite, non-negative viewport CSS pixels' });
                    }
                    if (coordinateClick && frame) {
                        return res.status(400).json({ error: 'coordinate click does not support frame; target the element by ref or selector instead' });
                    }

                    let locator = null;
                    let targetSelector = null;
                    if (!coordinateClick) {
                        ({ locator, selector: targetSelector } = await getLocator(page, selector, element, ref, frame));
                        if (!locator) {
                            if (!selector && !element && !ref) {
                                return res.status(400).json({ error: 'selector, element, ref, or x+y is required for click action' });
                            }
                            return sendTargetNotFound(res, 'Click', targetSelector);
                        }
                    }

                    const locatorClickOptions = { timeout: CLICK_ACTION_TIMEOUT_MS };
                    const mouseClickOptions = {};
                    if (button) {
                        locatorClickOptions.button = button;
                        mouseClickOptions.button = button;
                    }
                    if (clickCount) {
                        locatorClickOptions.clickCount = clickCount;
                        mouseClickOptions.clickCount = clickCount;
                    }
                    if (delay) {
                        locatorClickOptions.delay = delay;
                        mouseClickOptions.delay = delay;
                    }
                    if (params.doubleClick) {
                        locatorClickOptions.clickCount = 2;
                        mouseClickOptions.clickCount = 2;
                    }

                    // A hyperlink with target="_blank" (or window.open()) opens a new tab
                    // instead of navigating this page, so the click looks like a no-op
                    // unless we report the new tab back to the caller. registerPage()'s
                    // permanent 'popup' listener (set up when the tab was created) tracks
                    // the new page regardless; this local race just lets us report it
                    // immediately in this response instead of requiring a follow-up
                    // action=tabs call. ponytail: short fixed timeout, not a full
                    // navigation-settled wait — good enough since popups fire ~immediately
                    // on click; upgrade to polling context.pages() if that ever proves flaky.
                    const popupPromise = page.waitForEvent('popup', { timeout: 1500 }).catch(() => null);

                    let interaction = 'locator';
                    let coordinates = null;
                    if (coordinateClick) {
                        await page.mouse.click(clickX, clickY, mouseClickOptions);
                        interaction = 'coordinate';
                        coordinates = { x: clickX, y: clickY };
                        console.log(`  Coordinate click successful at: x=${clickX}, y=${clickY}`);
                    } else {
                        await locator.scrollIntoViewIfNeeded({ timeout: CLICK_ACTION_TIMEOUT_MS });
                        const flutterControl = await getFlutterSemanticControl(page, locator, frame);
                        if (flutterControl) {
                            const box = await locator.boundingBox();
                            if (!box || box.width <= 0 || box.height <= 0) {
                                return res.status(400).json({
                                    error: `Flutter semantic control has no visible bounds: ${targetSelector}`,
                                });
                            }
                            const centerX = box.x + box.width / 2;
                            const centerY = box.y + box.height / 2;
                            await page.mouse.click(centerX, centerY, mouseClickOptions);
                            interaction = 'flutter-canvas-coordinate';
                            coordinates = { x: centerX, y: centerY };
                            console.log(`  Flutter canvas click successful on: ${targetSelector} at x=${centerX}, y=${centerY}`);
                        } else {
                            console.log(`  Attempting to click: ${targetSelector}`);
                            await locator.click(locatorClickOptions);
                            console.log(`  Click successful on: ${targetSelector}`);
                        }
                    }

                    let newTab = null;
                    const popup = await popupPromise;
                    if (popup) {
                        const newTargetId = registerPage(popup, tabProfiles.get(pageKey) || 'default');
                        try { await popup.waitForLoadState('domcontentloaded', { timeout: 5000 }); } catch (_) { }
                        newTab = { targetId: newTargetId, url: popup.url(), title: await popup.title().catch(() => '') };
                        console.log(`  Click opened new tab: ${newTab.targetId} (${newTab.url})`);
                    }

                    res.json({
                        ok: true,
                        ...(targetSelector ? { selector: targetSelector } : {}),
                        interaction,
                        ...(coordinates ? { coordinates } : {}),
                        ...(newTab ? { newTab } : {}),
                    });
                } catch (clickError) {
                    sendActionFailure(res, 'Click', clickError);
                }
                break;
            }

            case 'hover': {
                try {
                    const { locator, selector: targetSelector } = await getLocator(page, selector, element, ref, frame);
                    if (!locator) {
                        return res.status(400).json({ error: 'selector, element, or ref is required for hover action' });
                    }

                    console.log(`  Attempting to hover: ${targetSelector}`);
                    await locator.scrollIntoViewIfNeeded();
                    await locator.hover({ timeout: DEFAULT_ACTION_TIMEOUT_MS });
                    console.log(`  Hover successful on: ${targetSelector}`);
                    res.json({ ok: true, selector: targetSelector });
                } catch (hoverError) {
                    console.error('Hover action error:', hoverError);
                    res.status(500).json({ error: 'Hover action failed', details: hoverError.message });
                }
                break;
            }

            case 'scroll': {
                try {
                    if (x !== undefined || y !== undefined) {
                        // Scroll to a fixed position — run in the frame's window when specified.
                        const evalCtx = frameObj || page;
                        await evalCtx.evaluate(({ scrollX, scrollY }) => {
                            window.scrollTo(scrollX || 0, scrollY || 0);
                        }, { scrollX: x, scrollY: y });
                        console.log(`  Scrolled to position: x=${x}, y=${y}`);
                    } else if (selector || element || ref) {
                        const { locator } = await getLocator(page, selector, element, ref, frame);
                        if (locator) {
                            await locator.scrollIntoViewIfNeeded();
                        }
                        console.log(`  Scrolled element into view`);
                    } else {
                        // Scroll to bottom — run in the frame's window when specified.
                        const evalCtx = frameObj || page;
                        await evalCtx.evaluate(() => {
                            window.scrollTo(0, document.body.scrollHeight);
                        });
                        console.log(`  Scrolled to bottom`);
                    }
                    res.json({ ok: true });
                } catch (scrollError) {
                    console.error('Scroll action error:', scrollError);
                    res.status(500).json({ error: 'Scroll action failed', details: scrollError.message });
                }
                break;
            }

            case 'press': {
                try {
                    const key = text || params.key;
                    if (!key) {
                        return res.status(400).json({ error: 'key or text is required for press action' });
                    }
                    await page.keyboard.press(key);
                    res.json({ ok: true, key });
                } catch (pressError) {
                    console.error('Press action error:', pressError);
                    res.status(500).json({ error: 'Press action failed', details: pressError.message });
                }
                break;
            }

            case 'select': {
                try {
                    const values = params.values;
                    if (!values || !Array.isArray(values) || values.length === 0) {
                        return res.status(400).json({ error: 'values (non-empty array) is required for select action' });
                    }
                    const { locator, selector: targetSelector } = await getLocator(page, selector, element, ref, frame);
                    if (!locator) {
                        return res.status(400).json({ error: 'selector, element, or ref is required for select action' });
                    }

                    console.log(`  Selecting values [${values.join(', ')}] in: ${targetSelector}`);
                    await locator.selectOption(values, { timeout: DEFAULT_ACTION_TIMEOUT_MS });
                    console.log(`  Select successful on: ${targetSelector}`);
                    res.json({ ok: true, selector: targetSelector, values });
                } catch (selectError) {
                    console.error('Select action error:', selectError);
                    res.status(500).json({ error: 'Select action failed', details: selectError.message });
                }
                break;
            }

            case 'fill': {
                try {
                    const fields = params.fields;
                    if (!fields || !Array.isArray(fields) || fields.length === 0) {
                        return res.status(400).json({ error: 'fields (non-empty array of {ref, value}) is required for fill action' });
                    }

                    const results = [];
                    for (const field of fields) {
                        const fieldRef = field.ref || field.element || field.selector;
                        const value = field.value != null ? String(field.value) : '';
                        if (!fieldRef) {
                            results.push({ error: 'field missing ref/element/selector' });
                            continue;
                        }
                        const { locator } = await getLocator(page, field.selector, field.element, field.ref, frame);
                        if (!locator) {
                            results.push({ ref: fieldRef, error: 'element not found' });
                            continue;
                        }
                        await locator.scrollIntoViewIfNeeded({ timeout: DEFAULT_ACTION_TIMEOUT_MS });
                        await locator.fill(value, { timeout: DEFAULT_ACTION_TIMEOUT_MS });
                        results.push({ ref: fieldRef, ok: true });
                    }
                    console.log(`  Filled ${results.filter(r => r.ok).length}/${fields.length} fields`);
                    res.json({ ok: true, results });
                } catch (fillError) {
                    console.error('Fill action error:', fillError);
                    res.status(500).json({ error: 'Fill action failed', details: fillError.message });
                }
                break;
            }

            case 'drag': {
                try {
                    const startRef = params.startRef;
                    const endRef = params.endRef;
                    if (!startRef || !endRef) {
                        return res.status(400).json({ error: 'startRef and endRef are required for drag action' });
                    }

                    const { locator: srcLocator } = await getLocator(page, null, null, startRef, frame);
                    const { locator: dstLocator } = await getLocator(page, null, null, endRef, frame);
                    if (!srcLocator || !dstLocator) {
                        return res.status(400).json({ error: 'Could not resolve startRef or endRef elements' });
                    }

                    await srcLocator.dragTo(dstLocator, { timeout: DEFAULT_ACTION_TIMEOUT_MS });
                    console.log(`  Dragged ${startRef} -> ${endRef}`);
                    res.json({ ok: true, startRef, endRef });
                } catch (dragError) {
                    console.error('Drag action error:', dragError);
                    res.status(500).json({ error: 'Drag action failed', details: dragError.message });
                }
                break;
            }

            case 'wait': {
                try {
                    const targetSelector = resolveSelector(selector, element, ref);
                    if (targetSelector) {
                        const timeout = params.timeout || params.timeoutMs || DEFAULT_ACTION_TIMEOUT_MS;
                        console.log(`  Waiting for element: ${targetSelector} (timeout: ${timeout}ms)`);
                        // waitForSelector understands the frame context when called
                        // on a Frame object, so route through frameObj when available.
                        const waitCtx = frameObj || page;
                        await waitCtx.waitForSelector(targetSelector, { timeout });
                        console.log(`  Element found: ${targetSelector}`);
                        res.json({ ok: true, selector: targetSelector });
                    } else if (params.timeMs || params.timeout) {
                        const ms = parseInt(params.timeMs || params.timeout);
                        const cappedMs = Math.min(ms, DEFAULT_ACTION_TIMEOUT_MS);
                        console.log(`  Waiting for ${cappedMs}ms`);
                        await new Promise(resolve => setTimeout(resolve, cappedMs));
                        console.log(`  Wait complete`);
                        res.json({ ok: true, timeout: cappedMs });
                    } else {
                        return res.status(400).json({ error: 'selector, element, ref, timeMs, or timeout is required for wait action' });
                    }
                } catch (waitError) {
                    console.error('Wait action error:', waitError);
                    res.status(500).json({ error: 'Wait action failed', details: waitError.message });
                }
                break;
            }

            case 'scrollIntoView': {
                try {
                    const { locator, selector: targetSelector } = await getLocator(page, selector, element, ref, frame);
                    if (!locator) {
                        return res.status(400).json({ error: 'selector, element, or ref is required for scrollIntoView action' });
                    }
                    await locator.scrollIntoViewIfNeeded({ timeout: DEFAULT_ACTION_TIMEOUT_MS });
                    console.log(`  Scrolled into view: ${targetSelector}`);
                    res.json({ ok: true, selector: targetSelector });
                } catch (scrollIntoViewError) {
                    console.error('ScrollIntoView action error:', scrollIntoViewError);
                    res.status(500).json({ error: 'ScrollIntoView action failed', details: scrollIntoViewError.message });
                }
                break;
            }

            default:
                res.status(400).json({
                    error: `Unknown action: ${kind}. Supported: close, back, evaluate, axe_scan, type, click, hover, scroll, scrollIntoView, press, select, fill, drag, wait. To set CSS viewport size, pass width+height on /tabs/open or /start — not act.`
                });
        }
    } catch (error) {
        console.error('Error in /act endpoint:', error);
        res.status(500).json({ error: error.message });
    }
});

// ── Console messages ─────────────────────────────────────────────────────

app.get('/console', async (req, res) => {
    try {
        const { targetId, level } = req.query;
        let messages = [];

        if (targetId && consoleMessages.has(targetId)) {
            messages = consoleMessages.get(targetId) || [];
            touchTab(targetId);
        } else if (targetId) {
            return res.status(404).json({ error: 'Tab not found' });
        } else {
            for (const [tabId, tabMessages] of consoleMessages.entries()) {
                messages = messages.concat(tabMessages.map(m => ({ ...m, targetId: tabId })));
            }
        }

        if (level) {
            messages = messages.filter(m => m.type === level);
        }

        res.json({ messages, total: messages.length });
    } catch (error) {
        res.status(500).json({ error: error.message });
    }
});

// ── Network requests ─────────────────────────────────────────────────────

app.get('/network', async (req, res) => {
    try {
        const { targetId, method, resourceType, status, url: urlFilter } = req.query;
        let requests = [];

        if (targetId && networkRequests.has(targetId)) {
            requests = networkRequests.get(targetId) || [];
            touchTab(targetId);
        } else if (targetId) {
            return res.status(404).json({ error: 'Tab not found' });
        } else {
            for (const [tabId, tabRequests] of networkRequests.entries()) {
                requests = requests.concat(tabRequests.map(r => ({ ...r, targetId: tabId })));
            }
        }

        if (method) {
            requests = requests.filter(r => r.method.toLowerCase() === method.toLowerCase());
        }
        if (resourceType) {
            requests = requests.filter(r => r.resourceType === resourceType);
        }
        if (status) {
            requests = requests.filter(r => r.status === status);
        }
        if (urlFilter) {
            requests = requests.filter(r => r.url.includes(urlFilter));
        }

        res.json({ requests, total: requests.length });
    } catch (error) {
        res.status(500).json({ error: error.message });
    }
});

// Clear network requests
app.delete('/network', async (req, res) => {
    try {
        const { targetId } = req.query;

        if (targetId) {
            if (networkRequests.has(targetId)) {
                networkRequests.set(targetId, []);
                res.json({ ok: true, message: `Network requests cleared for tab ${targetId}` });
            } else {
                res.status(404).json({ error: 'Tab not found' });
            }
        } else {
            for (const [tabId] of networkRequests.entries()) {
                networkRequests.set(tabId, []);
            }
            res.json({ ok: true, message: 'All network requests cleared' });
        }
    } catch (error) {
        res.status(500).json({ error: error.message });
    }
});

// Get active profiles
app.get('/profiles', async (req, res) => {
    const profileList = Array.from(contexts.keys());
    res.json({ profiles: profileList.length > 0 ? profileList : ['default'] });
});

// Close all tabs and destroy a named profile context
app.delete('/profiles/:profileId', async (req, res) => {
    try {
        const { profileId } = req.params;
        if (!contexts.has(profileId)) {
            return res.status(404).json({ error: `Profile "${profileId}" not found` });
        }

        // Close all tabs belonging to this profile
        const tabsToClose = Array.from(tabProfiles.entries())
            .filter(([, pid]) => pid === profileId)
            .map(([tid]) => tid);

        for (const tid of tabsToClose) {
            const page = pages.get(tid);
            if (page) {
                try { await page.close(); } catch (_) { }
            }
            cleanupTab(tid);
        }

        // Destroy the context
        const ctx = contexts.get(profileId);
        try { await ctx.close(); } catch (_) { }
        contexts.delete(profileId);

        console.log(`Profile "${profileId}" closed (${tabsToClose.length} tab(s) removed)`);
        res.json({ ok: true, profile: profileId, tabsClosed: tabsToClose.length });
    } catch (error) {
        res.status(500).json({ error: error.message });
    }
});

// ═════════════════════════════════════════════════════════════════════════
// SERVER LIFECYCLE
// ═════════════════════════════════════════════════════════════════════════

app.listen(PORT, process.env.BROWSER_HOST || '127.0.0.1', () => {
    console.log(`Browser control server running on port ${PORT}`);
    console.log(`Health check: http://localhost:${PORT}/`);
    console.log(`Idle tab timeout: ${TAB_IDLE_TIMEOUT_MS / 60000} min (sweep every ${TAB_SWEEP_INTERVAL_MS / 1000}s)`);
    setInterval(sweepIdleTabs, TAB_SWEEP_INTERVAL_MS);
});

process.on('SIGTERM', async () => {
    console.log('SIGTERM received, closing browser...');
    if (browser) {
        await browser.close();
    }
    process.exit(0);
});

process.on('SIGINT', async () => {
    console.log('SIGINT received, closing browser...');
    if (browser) {
        await browser.close();
    }
    process.exit(0);
});
