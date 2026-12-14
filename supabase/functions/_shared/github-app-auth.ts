import { createSign } from "node:crypto";

const GITHUB_API = "https://api.github.com";
const REFRESH_MARGIN_MS = 5 * 60 * 1000;
const GITHUB_API_VERSION = "2022-11-28";

type CachedToken = { token: string; expiresAtMs: number };

const tokenCache = new Map<number, CachedToken>();
let installationMapCache: Map<string, number> | Record<string, number> | null =
  null;

export class GitHubAppAuthError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "GitHubAppAuthError";
  }
}

function normalizePem(raw: string): string {
  let text = raw.trim();
  if (text.includes("\\n") && !text.includes("\n")) {
    text = text.replace(/\\n/g, "\n");
  }
  return text;
}

function appId(): string {
  return (
    Deno.env.get("CONDUCTOR_GITHUB_APP_ID") ??
      Deno.env.get("GITHUB_APP_ID") ??
      Deno.env.get("GITHUB_APP_CLIENT_ID") ??
      ""
  ).trim();
}

function privateKeyPem(): string {
  return normalizePem(
    Deno.env.get("CONDUCTOR_GITHUB_APP_PRIVATE_KEY") ??
      Deno.env.get("GITHUB_APP_PRIVATE_KEY") ??
      "",
  );
}

export function isAppConfigured(): boolean {
  return Boolean(appId() && privateKeyPem());
}

function b64url(data: string | Uint8Array): string {
  const bytes = typeof data === "string"
    ? new TextEncoder().encode(data)
    : data;
  const binary = String.fromCharCode(...bytes);
  return btoa(binary)
    .replace(/\+/g, "-")
    .replace(/\//g, "_")
    .replace(/=+$/g, "");
}

function githubRequestHeaders(tokenOrJwt: string): Record<string, string> {
  return {
    Authorization: `Bearer ${tokenOrJwt}`,
    Accept: "application/vnd.github+json",
    "X-GitHub-Api-Version": GITHUB_API_VERSION,
  };
}

function buildJwt(): string {
  const pem = privateKeyPem();
  const now = Math.floor(Date.now() / 1000);
  const header = b64url(JSON.stringify({ alg: "RS256", typ: "JWT" }));
  const payload = b64url(JSON.stringify({
    iat: now - 60,
    exp: now + 540,
    iss: appId(),
  }));
  const signingInput = `${header}.${payload}`;
  const signer = createSign("RSA-SHA256");
  signer.update(signingInput);
  const signature = signer.sign(pem);
  return `${signingInput}.${b64url(signature)}`;
}

function jwtHeaders(jwt: string): Record<string, string> {
  return githubRequestHeaders(jwt);
}

async function ghJson<T>(
  url: string,
  headers: Record<string, string>,
  init: RequestInit = {},
): Promise<T> {
  const response = await fetch(url, {
    ...init,
    headers: { ...headers, ...init.headers },
  });
  if (!response.ok) {
    const body = (await response.text()).slice(0, 200);
    throw new GitHubAppAuthError(`GitHub API ${response.status}: ${body}`);
  }
  return await response.json() as T;
}

function installationIdForOrg(
  mapping: Map<string, number> | Record<string, number>,
  orgKey: string,
): number | undefined {
  if (mapping instanceof Map) return mapping.get(orgKey);
  return mapping[orgKey];
}

type GitHubInstallation = {
  id: number;
  account?: { login?: string };
};

async function installationMap(
  jwt: string,
): Promise<Map<string, number> | Record<string, number>> {
  const override = (Deno.env.get("GITHUB_APP_INSTALLATIONS") ?? "").trim();
  if (override) {
    const raw = JSON.parse(override) as Record<string, number>;
    return Object.fromEntries(
      Object.entries(raw).map(([org, id]) => [org.toLowerCase(), Number(id)]),
    );
  }
  if (installationMapCache) return installationMapCache;

  const data = await ghJson<GitHubInstallation[]>(
    `${GITHUB_API}/app/installations?per_page=100`,
    jwtHeaders(jwt),
  );
  const mapping = new Map<string, number>();
  for (const inst of data) {
    const login = inst.account?.login ?? "";
    if (login) mapping.set(login.toLowerCase(), inst.id);
  }
  installationMapCache = mapping;
  return mapping;
}

export async function mintInstallationToken(org: string): Promise<string> {
  if (!isAppConfigured()) {
    throw new GitHubAppAuthError(
      "GitHub App is not configured: set GITHUB_APP_ID and GITHUB_APP_PRIVATE_KEY",
    );
  }

  const orgKey = org.trim().toLowerCase();
  if (!orgKey) throw new GitHubAppAuthError("org is required");

  const jwt = buildJwt();
  const mapping = await installationMap(jwt);
  const instId = installationIdForOrg(mapping, orgKey);
  if (instId === undefined || instId === null) {
    const installed = mapping instanceof Map
      ? [...mapping.keys()].sort()
      : Object.keys(mapping).sort();
    throw new GitHubAppAuthError(
      `No GitHub App installation found for org '${org}'. Installed in: ${
        installed.join(", ") || "(none)"
      }`,
    );
  }

  const cached = tokenCache.get(instId);
  if (cached && cached.expiresAtMs - Date.now() > REFRESH_MARGIN_MS) {
    return cached.token;
  }

  const data = await ghJson<{ token: string; expires_at: string }>(
    `${GITHUB_API}/app/installations/${instId}/access_tokens`,
    jwtHeaders(jwt),
    { method: "POST" },
  );
  tokenCache.set(instId, {
    token: data.token,
    expiresAtMs: Date.parse(data.expires_at),
  });
  return data.token;
}

export async function resolveGitHubToken(org: string): Promise<string> {
  return await mintInstallationToken(org);
}

export async function listInstalledOrgLogins(): Promise<string[]> {
  if (!isAppConfigured()) {
    throw new GitHubAppAuthError(
      "GitHub App is not configured: set GITHUB_APP_ID and GITHUB_APP_PRIVATE_KEY",
    );
  }
  const mapping = await installationMap(buildJwt());
  return (mapping instanceof Map ? [...mapping.keys()] : Object.keys(mapping))
    .sort();
}

export async function listInstallationRepositories(
  org: string,
): Promise<string[]> {
  const orgKey = org.trim().toLowerCase();
  const token = await mintInstallationToken(orgKey);
  const repos: string[] = [];
  for (let page = 1; page <= 20; page += 1) {
    const data = await ghJson<{
      repositories?: Array<{
        full_name?: string;
        owner?: { login?: string };
      }>;
    }>(
      `${GITHUB_API}/installation/repositories?per_page=100&page=${page}`,
      githubRequestHeaders(token),
    );
    const batch = data.repositories ?? [];
    if (batch.length === 0) break;
    for (const repo of batch) {
      const fullName = repo.full_name?.trim();
      const owner = repo.owner?.login?.trim().toLowerCase();
      if (!fullName || owner !== orgKey) continue;
      repos.push(fullName);
    }
    if (batch.length < 100) break;
  }
  return repos.sort((left, right) => left.localeCompare(right));
}

// ponytail: test-only reset for in-process cache between self-checks
export function _resetCachesForTests(): void {
  tokenCache.clear();
  installationMapCache = null;
}

if (import.meta.main) {
  const sample = b64url('{"alg":"RS256","typ":"JWT"}');
  if (sample !== "eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCJ9") {
    throw new Error(`b64url self-check failed: ${sample}`);
  }
  const pem = normalizePem("line1\\nline2");
  if (pem !== "line1\nline2") {
    throw new Error("normalizePem self-check failed");
  }
  console.log("github-app-auth self-check ok");
}
