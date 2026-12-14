import "@supabase/functions-js/edge-runtime.d.ts";

import { createSupabaseContext } from "@supabase/server";
import type { SupabaseClient } from "@supabase/supabase-js";

import {
  listInstalledOrgLogins,
  resolveGitHubToken,
} from "../_shared/github-app-auth.ts";

type JsonValue =
  | null
  | boolean
  | number
  | string
  | JsonValue[]
  | { [key: string]: JsonValue };
type JsonObject = { [key: string]: JsonValue };
type SupabaseAdminClient = SupabaseClient<any, "public", any>;

export type FiledBugSource = "verifier" | "quality_check";

export type FiledBugIssue = {
  repository: string;
  issueNumber: number;
  htmlUrl: string;
  title: string;
  state: "open" | "closed";
  source: FiledBugSource;
  labels: string[];
  githubCreatedAt: string | null;
};

class GitHubRateLimitError extends Error {
  constructor() {
    super("GitHub rate limited");
    this.name = "GitHubRateLimitError";
  }
}

const GITHUB_API = "https://api.github.com";
const GITHUB_API_VERSION = "2022-11-28";
const REPOSITORY_PATTERN = /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/;
const ISSUE_URL_PATTERN =
  /^https:\/\/github\.com\/([A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+)\/issues\/(\d+)$/;
const VERIFIER_LABEL = "qa:verifier";
const QUALITY_CHECK_LABEL = "qa:quality-check";
const SEARCH_LABELS = [VERIFIER_LABEL, QUALITY_CHECK_LABEL] as const;
const MAX_SEARCH_PAGES = 10;

function jsonResponse(body: JsonObject, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json; charset=utf-8" },
  });
}

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value && typeof value === "object" && !Array.isArray(value));
}

/** Empty allowlist means every org the App is installed on. */
export function parseAllowedOrgs(
  raw: string | string[] | undefined,
): Set<string> | null {
  const parts = Array.isArray(raw) ? raw : (raw ?? "").split(",");
  const orgs = parts.map((org) => org.trim().toLowerCase()).filter(Boolean);
  return orgs.length === 0 ? null : new Set(orgs);
}

function orgIsAllowed(org: string, allowed: Set<string> | null): boolean {
  return allowed === null || allowed.has(org.toLowerCase());
}

function validateOrg(org: unknown, allowed: Set<string> | null): string {
  if (
    typeof org !== "string" ||
    org.length > 100 ||
    !/^[A-Za-z0-9_.-]+$/.test(org)
  ) {
    throw new Error("Invalid organization");
  }
  if (!orgIsAllowed(org, allowed)) {
    throw new Error("Organization is not allowed");
  }
  return org.toLowerCase();
}

export function classifyFiledBugSource(
  labels: string[],
): FiledBugSource | null {
  const names = new Set(labels.map((label) => label.trim().toLowerCase()));
  if (names.has(VERIFIER_LABEL)) return "verifier";
  if (names.has(QUALITY_CHECK_LABEL)) return "quality_check";
  return null;
}

function readLabels(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  const labels: string[] = [];
  for (const item of value) {
    if (typeof item === "string" && item.trim()) {
      labels.push(item.trim());
      continue;
    }
    if (isRecord(item) && typeof item.name === "string" && item.name.trim()) {
      labels.push(item.name.trim());
    }
  }
  return labels;
}

export function parseSearchIssue(item: unknown): FiledBugIssue | null {
  if (!isRecord(item)) return null;
  const htmlUrl = typeof item.html_url === "string" ? item.html_url.trim() : "";
  const match = ISSUE_URL_PATTERN.exec(htmlUrl);
  if (!match) return null;
  const repository = match[1];
  const issueNumber = Number.parseInt(match[2], 10);
  if (!REPOSITORY_PATTERN.test(repository) || !Number.isInteger(issueNumber)) {
    return null;
  }
  const labels = readLabels(item.labels);
  const source = classifyFiledBugSource(labels);
  if (!source) return null;
  const state = item.state === "closed" ? "closed" : "open";
  const title = typeof item.title === "string" ? item.title.slice(0, 500) : "";
  const githubCreatedAt =
    typeof item.created_at === "string" && item.created_at ? item.created_at : null;
  return {
    repository,
    issueNumber,
    htmlUrl,
    title,
    state,
    source,
    labels,
    githubCreatedAt,
  };
}

async function githubJson<T>(token: string, path: string): Promise<T> {
  const response = await fetch(`${GITHUB_API}${path}`, {
    headers: {
      accept: "application/vnd.github+json",
      authorization: `Bearer ${token}`,
      "user-agent": "conductor-builder-issue-sync",
      "x-github-api-version": GITHUB_API_VERSION,
    },
  });
  if (response.status === 403 || response.status === 429) {
    throw new GitHubRateLimitError();
  }
  if (!response.ok) {
    throw new Error(`GitHub request failed with status ${response.status}`);
  }
  return await response.json() as T;
}

async function loadAllowedOrgs(
  supabase: SupabaseAdminClient,
): Promise<Set<string> | null> {
  const { data, error } = await supabase
    .from("builder_repository_spec_sync_settings")
    .select("allowed_orgs")
    .eq("id", 1)
    .maybeSingle();
  if (error) throw new Error("Failed to load repository spec sync settings");
  return parseAllowedOrgs(
    Array.isArray(data?.allowed_orgs) ? data.allowed_orgs : undefined,
  );
}

async function orgsToSync(
  supabase: SupabaseAdminClient,
  requested: unknown,
): Promise<string[]> {
  const allowed = await loadAllowedOrgs(supabase);
  if (requested !== undefined) {
    if (!Array.isArray(requested) || requested.length > 50) {
      throw new Error("orgs must be an array with at most 50 entries");
    }
    return [...new Set(requested.map((org) => validateOrg(org, allowed)))];
  }
  return (await listInstalledOrgLogins())
    .filter((org) => orgIsAllowed(org, allowed))
    .map((org) => validateOrg(org, allowed));
}

async function searchIssuesForLabel(
  token: string,
  org: string,
  label: string,
): Promise<FiledBugIssue[]> {
  const issues: FiledBugIssue[] = [];
  const query = encodeURIComponent(`org:${org} is:issue label:"${label}"`);
  // ponytail: GitHub search caps at 1000 results; raise to repo-local list if an org exceeds that.
  for (let page = 1; page <= MAX_SEARCH_PAGES; page += 1) {
    const data = await githubJson<{ items?: unknown[] }>(
      token,
      `/search/issues?q=${query}&per_page=100&page=${page}`,
    );
    const items = Array.isArray(data.items) ? data.items : [];
    if (items.length === 0) break;
    for (const item of items) {
      const parsed = parseSearchIssue(item);
      if (parsed) issues.push(parsed);
    }
    if (items.length < 100) break;
  }
  return issues;
}

function dedupeIssues(issues: FiledBugIssue[]): FiledBugIssue[] {
  const byKey = new Map<string, FiledBugIssue>();
  for (const issue of issues) {
    byKey.set(`${issue.repository}#${issue.issueNumber}`, issue);
  }
  return [...byKey.values()];
}

async function syncOrg(
  supabase: SupabaseAdminClient,
  org: string,
): Promise<JsonObject> {
  const token = await resolveGitHubToken(org);
  const found: FiledBugIssue[] = [];
  for (const label of SEARCH_LABELS) {
    found.push(...await searchIssuesForLabel(token, org, label));
  }
  const issues = dedupeIssues(found);
  const syncedAt = new Date().toISOString();
  if (issues.length > 0) {
    const { error } = await supabase.from("builder_github_issues").upsert(
      issues.map((issue) => ({
        repository: issue.repository,
        org: issue.repository.split("/")[0].toLowerCase(),
        issue_number: issue.issueNumber,
        html_url: issue.htmlUrl,
        title: issue.title,
        state: issue.state,
        source: issue.source,
        labels: issue.labels,
        github_created_at: issue.githubCreatedAt,
        synced_at: syncedAt,
      })),
      { onConflict: "repository,issue_number" },
    );
    if (error) throw new Error("Failed to upsert GitHub issues");
  }

  const { error: deleteError } = await supabase
    .from("builder_github_issues")
    .delete()
    .eq("org", org)
    .lt("synced_at", syncedAt);
  if (deleteError) throw new Error("Failed to remove stale GitHub issues");

  return {
    org,
    issues: issues.length,
    verifier: issues.filter((issue) => issue.source === "verifier").length,
    quality_check: issues.filter((issue) => issue.source === "quality_check")
      .length,
  };
}

export async function handler(req: Request): Promise<Response> {
  try {
    const { data: context, error: authError } = await createSupabaseContext(
      req,
      { auth: "secret:cron" },
    );
    if (authError) {
      return jsonResponse(
        { error: authError.message, code: authError.code },
        authError.status,
      );
    }
    if (req.method !== "POST") {
      return jsonResponse({ error: "Method not allowed" }, 405);
    }

    const body = await req.json().catch(() => ({}));
    if (
      typeof body !== "object" ||
      body === null ||
      Array.isArray(body)
    ) {
      return jsonResponse({ error: "Request body must be an object" }, 400);
    }
    const orgs = await orgsToSync(
      context.supabaseAdmin,
      (body as Record<string, unknown>).orgs,
    );
    const synced: JsonValue[] = [];
    const failures: JsonValue[] = [];
    for (const org of orgs) {
      try {
        synced.push(await syncOrg(context.supabaseAdmin, org));
      } catch (error) {
        console.error(`Failed to sync ${org}`, errorMessage(error));
        failures.push({
          org,
          error: error instanceof GitHubRateLimitError
            ? "GitHub rate limited"
            : "Organization sync failed",
        });
        if (error instanceof GitHubRateLimitError) break;
      }
    }

    return jsonResponse({
      status: failures.length === 0 ? "ok" : "partial_failure",
      synced,
      failures,
    }, failures.length === orgs.length && failures.length > 0 ? 500 : 200);
  } catch (error) {
    console.error("sync-builder-github-issues failed", error);
    return jsonResponse({ status: "error", error: "Sync failed" }, 500);
  }
}

if (import.meta.main) {
  Deno.serve(handler);
}
