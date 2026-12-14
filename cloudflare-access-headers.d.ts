/** Type declarations for cloudflare-access-headers.js (CJS). */

export function cfAccessCredentialsForHost(host: string): [string, string] | null;

export function cfAccessHeadersForUrl(url: string): Record<string, string>;

export function extraHttpHeaders(url: string): Record<string, string>;
