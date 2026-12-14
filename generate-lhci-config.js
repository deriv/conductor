#!/usr/bin/env node
/**
 * Generates lighthouserc.json from PERF_* environment variables.
 *
 * Run this script at CI startup before `lhci autorun` to ensure
 * all thresholds stay in sync with src/config/settings.py.
 *
 * Usage:
 *   node generate-lhci-config.js
 *   node generate-lhci-config.js --url https://staging.example.com
 *
 * The generated file overwrites lighthouserc.json in the current directory.
 */

'use strict';

const fs   = require('fs');
const path = require('path');

const { extraHttpHeaders } = require('./cloudflare-access-headers');

const args    = process.argv.slice(2);
const urlFlag = args.indexOf('--url');
const baseUrl = urlFlag !== -1 ? args[urlFlag + 1] : (process.env.BASE_URL ?? 'http://localhost:3000');

const perfScore  = parseFloat(process.env.PERF_LIGHTHOUSE_MIN_SCORE   ?? '0.8');
const fcpMs      = parseInt(process.env.PERF_FCP_THRESHOLD_MS          ?? '2000', 10);
const lcpMs      = parseInt(process.env.PERF_LCP_THRESHOLD_MS          ?? '2500', 10);
const cls        = parseFloat(process.env.PERF_CLS_THRESHOLD            ?? '0.1');
const tbtMs      = parseInt(process.env.PERF_TBT_THRESHOLD_MS           ?? '200',  10);
const ttiMs      = parseInt(process.env.PERF_TTI_THRESHOLD_MS           ?? '3500', 10);
const outputPath = process.env.PERF_LIGHTHOUSERC_PATH ?? 'lighthouserc.json';

const headers = extraHttpHeaders(baseUrl);
const collectSettings = {
  chromeFlags: '--no-sandbox --disable-dev-shm-usage',
};
if (Object.keys(headers).length) {
  collectSettings.extraHeaders = headers;
}

const config = {
  ci: {
    collect: {
      url: [baseUrl],
      numberOfRuns: 3,
      settings: collectSettings,
    },
    assert: {
      assertions: {
        'categories:performance':   ['error', { minScore: perfScore }],
        'first-contentful-paint':   ['error', { maxNumericValue: fcpMs }],
        'largest-contentful-paint': ['error', { maxNumericValue: lcpMs }],
        'cumulative-layout-shift':  ['error', { maxNumericValue: cls  }],
        'total-blocking-time':      ['warn',  { maxNumericValue: tbtMs }],
        'interactive':              ['warn',  { maxNumericValue: ttiMs }],
      },
    },
    upload: {
      target: 'filesystem',
      outputDir: '.lighthouseci',
    },
  },
};

const outPath = path.resolve(process.cwd(), outputPath);
fs.writeFileSync(outPath, JSON.stringify(config, null, 2) + '\n', 'utf8');
console.log(`Wrote Lighthouse CI config to ${outPath}`);
console.log(`  URL:           ${baseUrl}`);
console.log(`  Perf score:    >= ${perfScore}`);
console.log(`  FCP:           < ${fcpMs}ms`);
console.log(`  LCP:           < ${lcpMs}ms`);
console.log(`  CLS:           < ${cls}`);
console.log(`  TBT (warn):    < ${tbtMs}ms`);
console.log(`  TTI (warn):    < ${ttiMs}ms`);
