#!/usr/bin/env node
/**
 * Domain-scoped Cloudflare Access service-token credentials (JavaScript mirror
 * of src/tools/cloudflare_access.py — keep the two in sync).
 *
 * Maps request hostnames to CF Access service tokens so every protected domain
 * gets its own CF-Access-Client-Id / CF-Access-Client-Secret header pair instead
 * of one global pair being sent to every URL.
 *
 * The single configuration source is the CF_ACCESS_DOMAIN_MAP env var: a JSON
 * object whose keys are hostnames and whose values are either inline
 * credentials { "client_id": "...", "client_secret": "..." } or pointers to
 * dedicated env vars holding the pair
 * { "client_id_env": "...", "client_secret_env": "..." }.
 *
 * Treat the whole map as a secret when it carries inline credentials.
 *
 * Host matching is case-insensitive. An exact hostname match wins; otherwise the
 * longest registered parent domain matches, so one entry can cover a whole
 * subdomain tree.
 */

'use strict';

const DOMAIN_MAP_ENV = 'CF_ACCESS_DOMAIN_MAP';
const EXTRA_HEADERS_ENV = 'PERF_EXTRA_HTTP_HEADERS';

function registry() {
  /** Parse the CF_ACCESS_DOMAIN_MAP JSON env var into a hostname registry. */
  const raw = (process.env[DOMAIN_MAP_ENV] || '').trim();
  if (!raw) {
    return {};
  }
  let parsed;
  try {
    parsed = JSON.parse(raw);
  } catch (e) {
    console.warn(`cloudflare-access-headers: ${DOMAIN_MAP_ENV} is not valid JSON — ignoring`);
    return {};
  }
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
    console.warn(`cloudflare-access-headers: ${DOMAIN_MAP_ENV} must be a JSON object`);
    return {};
  }
  const reg = {};
  for (const [domain, entry] of Object.entries(parsed)) {
    if (typeof domain === 'string' && domain.trim()) {
      reg[domain.trim().toLowerCase()] = entry;
    }
  }
  return reg;
}

function matchDomain(host, reg) {
  /** Exact match first, then longest registered parent-domain match. */
  const normalized = host.toLowerCase();
  if (Object.prototype.hasOwnProperty.call(reg, normalized)) {
    return reg[normalized];
  }
  let bestDomain = '';
  let bestEntry;
  for (const [domain, entry] of Object.entries(reg)) {
    if (normalized.endsWith(`.${domain}`) && domain.length > bestDomain.length) {
      bestDomain = domain;
      bestEntry = entry;
    }
  }
  return bestEntry;
}

function credentialsFromEntry(host, entry) {
  /** Resolve a registry entry to a [clientId, clientSecret] pair, or null. */
  let clientId = '';
  let clientSecret = '';
  if (Array.isArray(entry) && entry.length === 2) {
    // [client-id env var, client-secret env var]
    clientId = (process.env[String(entry[0])] || '').trim();
    clientSecret = (process.env[String(entry[1])] || '').trim();
  } else if (entry && typeof entry === 'object') {
    if ('client_id_env' in entry || 'client_secret_env' in entry) {
      clientId = (process.env[String(entry.client_id_env || '')] || '').trim();
      clientSecret = (process.env[String(entry.client_secret_env || '')] || '').trim();
    } else {
      clientId = String(entry.client_id || '').trim();
      clientSecret = String(entry.client_secret || '').trim();
    }
  }
  if (clientId && clientSecret) {
    return [clientId, clientSecret];
  }
  if (clientId || clientSecret) {
    console.warn(
      `cloudflare-access-headers: incomplete service-token pair for '${host}' — ` +
        'both client_id and client_secret are required; no headers will be sent',
    );
  }
  return null;
}

function cfAccessCredentialsForHost(host) {
  /** Return the [clientId, clientSecret] service token for `host`, if any. */
  const normalized = String(host || '').trim().toLowerCase();
  if (!normalized) {
    return null;
  }
  const entry = matchDomain(normalized, registry());
  return entry === undefined ? null : credentialsFromEntry(normalized, entry);
}

function cfAccessHeadersForUrl(url) {
  /**
   * CF Access service-token headers for the hostname of `url`; empty object
   * when the URL has no hostname or the hostname has no configured credentials.
   */
  const trimmed = String(url || '').trim();
  if (!trimmed) {
    return {};
  }
  let host = '';
  try {
    host = new URL(trimmed).hostname || '';
  } catch (e) {
    return {};
  }
  const credentials = cfAccessCredentialsForHost(host);
  if (!credentials) {
    return {};
  }
  return {
    'CF-Access-Client-Id': credentials[0],
    'CF-Access-Client-Secret': credentials[1],
  };
}

function extraHttpHeaders(url) {
  /**
   * Headers for Lighthouse CI / Playwright runs against `url`.
   *
   * Precedence: explicit PERF_EXTRA_HTTP_HEADERS JSON (the Python performance
   * tool injects its fully resolved headers through this channel), then
   * domain-scoped credentials from CF_ACCESS_DOMAIN_MAP.
   */
  const raw = process.env[EXTRA_HEADERS_ENV];
  if (raw) {
    try {
      const parsed = JSON.parse(raw);
      if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
        return parsed;
      }
    } catch (e) {
      // ponytail: invalid JSON means no explicit headers; fall through to CF lookup
    }
  }
  return cfAccessHeadersForUrl(url);
}

module.exports = {
  cfAccessCredentialsForHost,
  cfAccessHeadersForUrl,
  extraHttpHeaders,
};
