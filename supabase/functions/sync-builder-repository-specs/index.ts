import "@supabase/functions-js/edge-runtime.d.ts";

import { createSupabaseContext } from "@supabase/server";
import type { SupabaseClient } from "@supabase/supabase-js";

import {
  listInstallationRepositories,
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

type GitHubRepository = {
  default_branch: string;
};

type GitHubCommit = {
  sha: string;
};

type GitHubRef = {
  object?: { sha?: string };
};

type GitHubTreeEntry = { path: string; type: string; sha?: string };

type GitHubTree = {
  truncated: boolean;
  tree: GitHubTreeEntry[];
};

type SyncState = {
  source_branch: string;
  source_sha: string;
};

type SyncSettings = {
  maxReposPerTick: number;
  allowedOrgs: Set<string> | null;
};

const DEFAULT_MAX_REPOS_PER_TICK = 100;
const MAX_REPOS_PER_TICK_CEILING = 500;

export type RepositorySpec = {
  specPath: string;
  status: "not_built" | "implemented";
};

class GitHubRateLimitError extends Error {
  constructor() {
    super("GitHub rate limited");
    this.name = "GitHubRateLimitError";
  }
}

/** GitHub answers 409 "Git Repository is empty." on ref/commit/tree reads. */
export class EmptyRepositoryError extends Error {
  constructor() {
    super("GitHub repository is empty");
    this.name = "EmptyRepositoryError";
  }
}

const GITHUB_API = "https://api.github.com";
const GITHUB_API_VERSION = "2022-11-28";
const REPOSITORY_PATTERN = /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/;
const SPEC_UPSERT_CHUNK = 500;
const SYNC_STATE_PAGE = 1000;

function jsonResponse(body: JsonObject, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json; charset=utf-8" },
  });
}

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

/** Empty allowlist means every org the App is installed on. */
export function parseAllowedOrgs(
  raw: string | string[] | undefined,
): Set<string> | null {
  const parts = Array.isArray(raw) ? raw : (raw ?? "").split(",");
  const orgs = parts.map((org) => org.trim().toLowerCase()).filter(Boolean);
  return orgs.length === 0 ? null : new Set(orgs);
}

export function clampMaxReposPerTick(value: unknown): number {
  const parsed = Number(value);
  if (!Number.isFinite(parsed)) return DEFAULT_MAX_REPOS_PER_TICK;
  return Math.min(
    MAX_REPOS_PER_TICK_CEILING,
    Math.max(1, Math.floor(parsed)),
  );
}

function orgIsAllowed(owner: string, allowed: Set<string> | null): boolean {
  return allowed === null || allowed.has(owner.toLowerCase());
}

function validateRepository(
  repository: unknown,
  allowed: Set<string> | null,
): string {
  if (
    typeof repository !== "string" ||
    repository.length > 200 ||
    !REPOSITORY_PATTERN.test(repository)
  ) {
    throw new Error("Invalid repository");
  }
  const [owner] = repository.split("/");
  if (!orgIsAllowed(owner, allowed)) {
    throw new Error("Repository organization is not allowed");
  }
  return repository;
}

function isImmediateTree(
  item: { path: string; type: string },
  skipName?: string,
): boolean {
  return (
    item.type === "tree" &&
    Boolean(item.path) &&
    !item.path.includes("/") &&
    item.path !== skipName
  );
}

function chunkItems<T>(items: T[], size: number): T[][] {
  const chunks: T[][] = [];
  for (let index = 0; index < items.length; index += size) {
    chunks.push(items.slice(index, index + size));
  }
  return chunks;
}

/** One row per change folder. Full-repo recursive trees truncate and miss archives. */
export function classifyOpenspecFolders(
  changes: Array<{ path: string; type: string }>,
  archives: Array<{ path: string; type: string }>,
): RepositorySpec[] {
  const specs: RepositorySpec[] = [];
  for (const item of changes) {
    if (!isImmediateTree(item, "archive")) continue;
    specs.push({
      specPath: `openspec/changes/${item.path}/proposal.md`,
      status: "not_built",
    });
  }
  for (const item of archives) {
    if (!isImmediateTree(item)) continue;
    specs.push({
      specPath: `openspec/changes/archive/${item.path}/proposal.md`,
      status: "implemented",
    });
  }
  return specs;
}

export function pickReposForTick(
  repositories: string[],
  lastSyncedAt: Map<string, string>,
  limit: number,
): string[] {
  return [...repositories]
    .sort((left, right) => {
      const leftAt = lastSyncedAt.get(left);
      const rightAt = lastSyncedAt.get(right);
      if (!leftAt && rightAt) return -1;
      if (leftAt && !rightAt) return 1;
      if (leftAt && rightAt && leftAt !== rightAt) {
        return leftAt.localeCompare(rightAt);
      }
      return left.localeCompare(right);
    })
    .slice(0, limit);
}

async function githubJson<T>(token: string, path: string): Promise<T> {
  const response = await fetch(`${GITHUB_API}${path}`, {
    headers: {
      accept: "application/vnd.github+json",
      authorization: `Bearer ${token}`,
      "user-agent": "conductor-builder-spec-sync",
      "x-github-api-version": GITHUB_API_VERSION,
    },
  });
  if (response.status === 403 || response.status === 429) {
    throw new GitHubRateLimitError();
  }
  if (response.status === 409) {
    throw new EmptyRepositoryError();
  }
  if (!response.ok) {
    throw new Error(`GitHub request failed with status ${response.status}`);
  }
  return await response.json() as T;
}

function treeChildSha(tree: GitHubTree, name: string): string | undefined {
  const child = tree.tree.find((item) =>
    item.type === "tree" && item.path === name
  );
  return typeof child?.sha === "string" && child.sha ? child.sha : undefined;
}

async function loadTreeLevel(
  token: string,
  owner: string,
  repo: string,
  sha: string,
): Promise<GitHubTree> {
  const tree = await githubJson<GitHubTree>(
    token,
    `/repos/${encodeURIComponent(owner)}/${encodeURIComponent(repo)}/git/trees/${
      encodeURIComponent(sha)
    }`,
  );
  if (tree.truncated) {
    throw new Error("GitHub tree was truncated; refusing a partial sync");
  }
  return tree;
}

async function listOpenspecSpecs(
  token: string,
  owner: string,
  repo: string,
  commitSha: string,
): Promise<RepositorySpec[]> {
  const root = await loadTreeLevel(token, owner, repo, commitSha);
  const openspecSha = treeChildSha(root, "openspec");
  if (!openspecSha) return [];
  const openspec = await loadTreeLevel(token, owner, repo, openspecSha);
  const changesSha = treeChildSha(openspec, "changes");
  if (!changesSha) return [];
  const changes = await loadTreeLevel(token, owner, repo, changesSha);
  const archiveSha = treeChildSha(changes, "archive");
  const archives = archiveSha
    ? await loadTreeLevel(token, owner, repo, archiveSha)
    : { truncated: false, tree: [] };
  return classifyOpenspecFolders(changes.tree, archives.tree);
}

async function loadSyncState(
  supabase: SupabaseAdminClient,
  repository: string,
): Promise<SyncState | null> {
  const { data, error } = await supabase
    .from("builder_repository_spec_sync_state")
    .select("source_branch,source_sha")
    .eq("repository", repository)
    .maybeSingle();
  if (error) throw new Error("Failed to load repository sync state");
  const branch = typeof data?.source_branch === "string"
    ? data.source_branch
    : "";
  const sha = typeof data?.source_sha === "string" ? data.source_sha : "";
  return branch && sha ? { source_branch: branch, source_sha: sha } : null;
}

async function saveSyncState(
  supabase: SupabaseAdminClient,
  repository: string,
  branch: string,
  sha: string,
): Promise<void> {
  const { error } = await supabase
    .from("builder_repository_spec_sync_state")
    .upsert({
      repository,
      source_branch: branch,
      source_sha: sha,
      last_synced_at: new Date().toISOString(),
    });
  if (error) throw new Error("Failed to save repository sync state");
}

export async function resolveHeadSha(
  token: string,
  owner: string,
  repo: string,
  knownBranch: string | undefined,
): Promise<{ branch: string; sha: string }> {
  if (knownBranch) {
    const ref = await githubJson<GitHubRef>(
      token,
      `/repos/${encodeURIComponent(owner)}/${encodeURIComponent(repo)}/git/ref/heads/${
        encodeURIComponent(knownBranch)
      }`,
    );
    const sha = typeof ref.object?.sha === "string" ? ref.object.sha : "";
    if (!sha) throw new Error("GitHub ref is missing object.sha");
    return { branch: knownBranch, sha };
  }

  const metadata = await githubJson<GitHubRepository>(
    token,
    `/repos/${encodeURIComponent(owner)}/${encodeURIComponent(repo)}`,
  );
  const branch = metadata.default_branch;
  if (!branch || branch.length > 255) {
    throw new Error("GitHub repository has no valid default branch");
  }
  const commit = await githubJson<GitHubCommit>(
    token,
    `/repos/${encodeURIComponent(owner)}/${encodeURIComponent(repo)}/commits/${
      encodeURIComponent(branch)
    }`,
  );
  return { branch, sha: commit.sha };
}

async function loadSyncSettings(
  supabase: SupabaseAdminClient,
): Promise<SyncSettings> {
  const { data, error } = await supabase
    .from("builder_repository_spec_sync_settings")
    .select("max_repos_per_tick,allowed_orgs")
    .eq("id", 1)
    .maybeSingle();
  if (error) throw new Error("Failed to load repository spec sync settings");
  return {
    maxReposPerTick: clampMaxReposPerTick(data?.max_repos_per_tick),
    allowedOrgs: parseAllowedOrgs(
      Array.isArray(data?.allowed_orgs) ? data.allowed_orgs : undefined,
    ),
  };
}

async function listInstalledRepositories(
  allowed: Set<string> | null,
): Promise<string[]> {
  const orgs = (await listInstalledOrgLogins()).filter((org) =>
    allowed === null || allowed.has(org)
  );
  const repositories: string[] = [];
  for (const org of orgs) {
    try {
      repositories.push(...await listInstallationRepositories(org));
    } catch (error) {
      console.error(`Failed to list repositories for ${org}`, errorMessage(error));
    }
  }
  return [
    ...new Set(repositories.map((repo) => validateRepository(repo, allowed))),
  ];
}

/**
 * PostgREST caps an unbounded select at 1000 rows. A truncated page makes the
 * repos it dropped look never-synced, so `pickReposForTick` puts them first and
 * they monopolize every tick while the rest of the fleet goes stale forever.
 * Ordering is required: each tick updates rows, and MVCC reshuffles heap order.
 */
export async function loadLastSyncedAt(
  supabase: SupabaseAdminClient,
): Promise<Map<string, string>> {
  const lastSyncedAt = new Map<string, string>();
  for (let from = 0; ; from += SYNC_STATE_PAGE) {
    const { data, error } = await supabase
      .from("builder_repository_spec_sync_state")
      .select("repository,last_synced_at")
      .order("repository", { ascending: true })
      .range(from, from + SYNC_STATE_PAGE - 1);
    if (error) throw new Error("Failed to load repository sync timestamps");
    for (const row of data ?? []) {
      if (
        typeof row.repository === "string" &&
        typeof row.last_synced_at === "string"
      ) {
        lastSyncedAt.set(row.repository, row.last_synced_at);
      }
    }
    if ((data?.length ?? 0) < SYNC_STATE_PAGE) return lastSyncedAt;
  }
}

async function repositoriesToSync(
  supabase: SupabaseAdminClient,
  requested: unknown,
): Promise<string[]> {
  const settings = await loadSyncSettings(supabase);
  if (requested !== undefined) {
    if (
      !Array.isArray(requested) ||
      requested.length > MAX_REPOS_PER_TICK_CEILING
    ) {
      throw new Error(
        `repositories must be an array with at most ${MAX_REPOS_PER_TICK_CEILING} entries`,
      );
    }
    return [
      ...new Set(
        requested.map((repo) => validateRepository(repo, settings.allowedOrgs)),
      ),
    ].sort();
  }

  const repositories = await listInstalledRepositories(settings.allowedOrgs);
  if (repositories.length === 0) return [];

  return pickReposForTick(
    repositories,
    await loadLastSyncedAt(supabase),
    settings.maxReposPerTick,
  );
}

async function syncRepository(
  supabase: SupabaseAdminClient,
  repository: string,
): Promise<JsonObject> {
  const [owner, repo] = validateRepository(repository, null).split("/");
  const token = await resolveGitHubToken(owner);
  const previous = await loadSyncState(supabase, repository);
  // A repo with no commits has no specs; still record the tick so it rotates
  // to the back of the queue instead of being retried first forever.
  const head = await resolveHeadSha(token, owner, repo, previous?.source_branch)
    .catch((error) => {
      if (error instanceof EmptyRepositoryError) return null;
      throw error;
    });
  // Folder listing is cheap enough to refresh every tick.
  const specs = head
    ? await listOpenspecSpecs(token, owner, repo, head.sha)
    : [];
  const syncedAt = new Date().toISOString();
  if (head && specs.length > 0) {
    for (const chunk of chunkItems(specs, SPEC_UPSERT_CHUNK)) {
      const { error } = await supabase.from("builder_repository_specs").upsert(
        chunk.map((spec) => ({
          repository,
          spec_path: spec.specPath,
          status: spec.status,
          source_branch: head.branch,
          source_sha: head.sha,
          synced_at: syncedAt,
        })),
        { onConflict: "repository,spec_path" },
      );
      if (error) throw new Error("Failed to upsert repository specs");
    }
  }

  const staleQuery = supabase
    .from("builder_repository_specs")
    .delete()
    .eq("repository", repository);
  const { error: deleteError } = specs.length === 0
    ? await staleQuery
    : await staleQuery.lt("synced_at", syncedAt);
  if (deleteError) throw new Error("Failed to remove stale repository specs");
  await saveSyncState(supabase, repository, head?.branch ?? "", head?.sha ?? "");

  return {
    repository,
    source_branch: head?.branch ?? "",
    source_sha: head?.sha ?? "",
    specs_not_built: specs.filter((spec) => spec.status === "not_built").length,
    specs_implemented: specs.filter((spec) => spec.status === "implemented")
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
    const repositories = await repositoriesToSync(
      context.supabaseAdmin,
      (body as Record<string, unknown>).repositories,
    );
    const synced: JsonValue[] = [];
    const failures: JsonValue[] = [];
    for (const repository of repositories) {
      try {
        synced.push(await syncRepository(context.supabaseAdmin, repository));
      } catch (error) {
        console.error(`Failed to sync ${repository}`, errorMessage(error));
        failures.push({
          repository,
          error: error instanceof GitHubRateLimitError
            ? "GitHub rate limited"
            : "Repository sync failed",
        });
        if (error instanceof GitHubRateLimitError) break;
      }
    }

    return jsonResponse({
      status: failures.length === 0 ? "ok" : "partial_failure",
      synced,
      failures,
    }, failures.length === repositories.length && failures.length > 0 ? 500 : 200);
  } catch (error) {
    console.error("sync-builder-repository-specs failed", error);
    return jsonResponse({ status: "error", error: "Sync failed" }, 500);
  }
}

if (import.meta.main) {
  Deno.serve(handler);
}
