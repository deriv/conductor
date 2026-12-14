import "@supabase/functions-js/edge-runtime.d.ts";

import { createSupabaseContext } from "@supabase/server";
import { resolveGitHubToken } from "./github-app-auth.ts";
import type { SupabaseClient } from "@supabase/supabase-js";

export type JsonValue =
  | null
  | boolean
  | number
  | string
  | JsonValue[]
  | { [key: string]: JsonValue };
type JsonObject = { [key: string]: JsonValue };

declare const EdgeRuntime: {
  waitUntil: (promise: Promise<unknown>) => void;
};

// ---------------------------------------------------------------------------
// Types
// ---------------------------------------------------------------------------

type GitHubTreeItem = {
  path: string;
  mode: string;
  type: "blob" | "tree" | "commit";
  sha: string;
  size?: number;
  url: string;
};

type GitHubTreeResponse = {
  sha: string;
  truncated: boolean;
  tree: GitHubTreeItem[];
};

type SyncConfig = {
  domain: string;
  owner: string;
  repo: string;
  branches: string[];
  tableName: string;
  batchSize: number;
};

export type SyncEnvNames = {
  batchSize: string;
  githubOwner: string;
  githubRepo: string;
  branches: string;
  domain: string;
  tableName: string;
};

export type BuildshipCoreApiSyncDefinition = {
  functionName: string;
  defaultConfig: SyncConfig;
  env: SyncEnvNames;
};

type KBRow = {
  domain: string;
  branch: string;
  file_path: string;
  file_name: string;
  workflow_name: string | null;
  source_repo: string;
  source_sha: string;
  content: string;
};

type BranchIndexStatus = { sourceSha: string | null; rowCount: number };
type SyncFailure = { path: string; error: string };
type SupabaseAdminClient = SupabaseClient<any, "public", any>;

// ---------------------------------------------------------------------------
// Constants
// ---------------------------------------------------------------------------

const MAX_FAILURES_IN_RESPONSE = 20;
const GITHUB_API_ORIGIN = "https://api.github.com";
const GITHUB_RAW_ORIGIN = "https://raw.githubusercontent.com";
const GITHUB_API_VERSION = "2022-11-28";
const GITHUB_USER_AGENT = "conductor-incident-kb-sync";

// Name of the secret key in Project Settings -> API Keys that callers must present.
// Override locally with CRON_SECRET_KEY_NAME=default if your local Supabase
// runtime exposes the secret key under the default key name.
const DEFAULT_CRON_SECRET_KEY_NAME = "cron";

/**
 * File path patterns to index from the BuildShip API workflow repo.
 * Only the top-level JSON files per workflow folder are included.
 * .mdx (UI editor JSX), schema.json (internal format metadata), and nested
 * trigger subdirectory files are excluded — they add noise without useful
 * incident investigation signal.
 */
const ALLOWED_FILE_NAMES = new Set([
  "nodes.json",
  "triggers.json",
  "inputs.json",
  "output.json",
  "meta.json",
]);

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

function requiredEnv(name: string, fallback?: string): string {
  const value = Deno.env.get(name) ?? fallback;
  if (!value) throw new Error(`Missing required environment variable: ${name}`);
  return value;
}

function optionalEnv(name: string, fallback: string): string {
  return Deno.env.get(name) ?? fallback;
}

function cronSecretKeyName(): string {
  return optionalEnv("CRON_SECRET_KEY_NAME", DEFAULT_CRON_SECRET_KEY_NAME);
}

function readConfig(definition: BuildshipCoreApiSyncDefinition): SyncConfig {
  const batchSize = Number(
    optionalEnv(
      definition.env.batchSize,
      String(definition.defaultConfig.batchSize),
    ),
  );

  const branches = optionalEnv(
    definition.env.branches,
    definition.defaultConfig.branches.join(","),
  )
    .split(",")
    .map((b) => b.trim())
    .filter((b) => b.length > 0);

  return {
    domain: optionalEnv(definition.env.domain, definition.defaultConfig.domain),
    owner: optionalEnv(definition.env.githubOwner, definition.defaultConfig.owner),
    repo: optionalEnv(definition.env.githubRepo, definition.defaultConfig.repo),
    branches,
    tableName: optionalEnv(definition.env.tableName, definition.defaultConfig.tableName),
    batchSize: Number.isFinite(batchSize) && batchSize > 0
      ? batchSize
      : definition.defaultConfig.batchSize,
  };
}

function jsonResponse(body: JsonObject, status = 200): Response {
  return new Response(JSON.stringify(body, null, 2), {
    status,
    headers: { "content-type": "application/json" },
  });
}

function logInfo(
  functionName: string,
  message: string,
  details: Record<string, unknown> = {},
): void {
  console.log(`[${functionName}] ${message}`, details);
}

function logError(
  functionName: string,
  message: string,
  details: Record<string, unknown> = {},
): void {
  console.error(`[${functionName}] ${message}`, details);
}

function errorMessage(error: unknown): string {
  if (error instanceof Error) return error.message;
  if (typeof error === "string") return error;

  try {
    return JSON.stringify(error);
  } catch (_jsonError) {
    return String(error);
  }
}

/**
 * Extract the workflow folder name from a path like
 * `workflows/example-validate-TY1j/nodes.json` → `"example-validate-TY1j"`.
 * Returns null for non-workflow paths (flow-id-to-label, README, etc.).
 */
function workflowNameFromPath(filePath: string): string | null {
  const match = filePath.match(/^workflows\/([^/]+)\/[^/]+$/);
  return match ? match[1] : null;
}

/**
 * Determine whether a tree item should be indexed.
 *
 * Include:
 *   - workflows/<name>/{nodes,triggers,inputs,output,meta}.json
 *   - flow-id-to-label/*.txt
 *   - README.md (root level)
 *
 * Exclude everything else (.mdx, schema.json, nested subdirectory files).
 */
function shouldIndex(item: GitHubTreeItem): boolean {
  if (item.type !== "blob") return false;

  const { path } = item;

  // Root README
  if (path === "README.md") return true;

  // flow-id-to-label/*.txt
  if (path.startsWith("flow-id-to-label/") && path.endsWith(".txt")) {
    return true;
  }

  // workflows/<name>/<file> — exactly one level deep, allowed file names only
  const workflowMatch = path.match(/^workflows\/[^/]+\/([^/]+)$/);
  if (workflowMatch) {
    return ALLOWED_FILE_NAMES.has(workflowMatch[1]);
  }

  return false;
}

// ---------------------------------------------------------------------------
// GitHub client
// ---------------------------------------------------------------------------

class GitHubClient {
  constructor(private readonly token: string) {}

  async getLatestCommitSha(config: SyncConfig, branch: string): Promise<string> {
    const commit = await this.fetchJson<{ sha: string }>(
      `/repos/${config.owner}/${config.repo}/commits/${encodeURIComponent(branch)}`,
    );
    return commit.sha;
  }

  async getFullTree(config: SyncConfig, commitSha: string): Promise<GitHubTreeItem[]> {
    const tree = await this.fetchJson<GitHubTreeResponse>(
      `/repos/${config.owner}/${config.repo}/git/trees/${commitSha}?recursive=1`,
    );

    if (tree.truncated) {
      throw new Error(
        "GitHub tree response was truncated; cannot safely sync all files",
      );
    }

    return tree.tree.filter(shouldIndex);
  }

  /**
   * Fetch raw file content from raw.githubusercontent.com instead of the
   * blob API endpoint. Raw CDN fetches are not counted against the GitHub
   * REST API rate limit (5 000 req/hr), which prevents exhaustion when
   * syncing large repositories on a tight cron interval.
   */
  async getRawContent(
    config: SyncConfig,
    branch: string,
    path: string,
  ): Promise<string> {
    const url = `${GITHUB_RAW_ORIGIN}/${config.owner}/${config.repo}/${branch}/${path}`;
    const response = await fetch(url, {
      headers: {
        authorization: `Bearer ${this.token}`,
        "user-agent": GITHUB_USER_AGENT,
      },
    });

    if (!response.ok) {
      const text = await response.text();
      throw new Error(
        `GitHub raw content request failed ${response.status} ${response.statusText}: ${text}`,
      );
    }

    return await response.text();
  }

  private async fetchJson<T>(pathOrUrl: string, absolute = false): Promise<T> {
    const url = absolute ? pathOrUrl : `${GITHUB_API_ORIGIN}${pathOrUrl}`;
    const response = await fetch(url, {
      headers: {
        accept: "application/vnd.github+json",
        authorization: `Bearer ${this.token}`,
        "x-github-api-version": GITHUB_API_VERSION,
        "user-agent": GITHUB_USER_AGENT,
      },
    });

    if (!response.ok) {
      const text = await response.text();
      throw new Error(
        `GitHub request failed ${response.status} ${response.statusText}: ${text}`,
      );
    }

    return await response.json() as T;
  }
}

// ---------------------------------------------------------------------------
// Supabase store
// ---------------------------------------------------------------------------

class IncidentKBStore {
  constructor(
    private readonly client: SupabaseAdminClient,
    private readonly tableName: string,
  ) {}

  async getBranchIndexStatus(domain: string, branch: string): Promise<BranchIndexStatus> {
    const { count, data, error } = await this.client
      .from(this.tableName)
      .select("source_sha", { count: "exact" })
      .eq("domain", domain)
      .eq("branch", branch)
      .limit(1);

    if (error) {
      throw new Error(
        `Failed to read ${this.tableName} for ${domain}/${branch}: ${errorMessage(error)}`,
      );
    }

    const rows = (data ?? []) as Array<{ source_sha?: string | null }>;
    return {
      sourceSha: rows[0]?.source_sha ?? null,
      rowCount: count ?? rows.length,
    };
  }

  async upsertRows(rows: KBRow[], batchSize: number): Promise<void> {
    for (let i = 0; i < rows.length; i += batchSize) {
      const batch = rows.slice(i, i + batchSize);
      const { error } = await this.client
        .from(this.tableName)
        .upsert(batch, { onConflict: "domain,branch,file_path" });

      if (error) {
        throw new Error(
          `Failed to upsert ${batch.length} rows into ${this.tableName}: ${errorMessage(error)}`,
        );
      }
    }
  }

  async deleteStaleRows(
    domain: string,
    branch: string,
    currentFilePaths: Set<string>,
  ): Promise<number> {
    const { data, error } = await this.client
      .from(this.tableName)
      .select("file_path")
      .eq("domain", domain)
      .eq("branch", branch);

    if (error) {
      throw new Error(
        `Failed to list existing rows in ${this.tableName} for ${domain}/${branch}: ${errorMessage(error)}`,
      );
    }

    const rows = (data ?? []) as Array<{ file_path: string }>;
    const stalePaths = rows
      .map((r) => r.file_path)
      .filter((fp) => !currentFilePaths.has(fp));

    for (const filePath of stalePaths) {
      const { error: delErr } = await this.client
        .from(this.tableName)
        .delete()
        .eq("domain", domain)
        .eq("branch", branch)
        .eq("file_path", filePath);

      if (delErr) {
        throw new Error(
          `Failed to delete stale row ${filePath} from ${this.tableName}: ${errorMessage(delErr)}`,
        );
      }
    }

    return stalePaths.length;
  }
}

// ---------------------------------------------------------------------------
// Sync logic
// ---------------------------------------------------------------------------

async function syncBuildshipCoreApi(
  definition: BuildshipCoreApiSyncDefinition,
  supabaseAdmin: SupabaseAdminClient,
): Promise<JsonObject> {
  const startedAt = Date.now();
  const config = readConfig(definition);
  const sourceRepo = `${config.owner}/${config.repo}`;
  const github = new GitHubClient(await resolveGitHubToken(config.owner));
  const store = new IncidentKBStore(supabaseAdmin, config.tableName);
  const branchResults: JsonObject[] = [];

  logInfo(definition.functionName, "sync config loaded", {
    domain: config.domain,
    source_repo: sourceRepo,
    branches: config.branches,
    table_name: config.tableName,
    batch_size: config.batchSize,
  });

  for (const branch of config.branches) {
    branchResults.push(
      await syncBranch({ definition, config, github, sourceRepo, store, branch }),
    );
  }

  return {
    status: branchResults.some(
      (r) => r.status === "error" || r.status === "partial_failure",
    )
      ? "partial_failure"
      : "ok",
    domain: config.domain,
    source_repo: sourceRepo,
    branches: branchResults as unknown as JsonValue,
    duration_seconds: Math.round((Date.now() - startedAt) / 100) / 10,
  };
}

async function syncBranch(params: {
  definition: BuildshipCoreApiSyncDefinition;
  config: SyncConfig;
  github: GitHubClient;
  sourceRepo: string;
  store: IncidentKBStore;
  branch: string;
}): Promise<JsonObject> {
  const { definition, config, github, sourceRepo, store, branch } = params;
  const branchStartedAt = Date.now();
  logInfo(definition.functionName, "branch sync started", {
    domain: config.domain,
    branch,
    source_repo: sourceRepo,
  });

  try {
    const latestSha = await github.getLatestCommitSha(config, branch);
    logInfo(definition.functionName, "latest branch commit resolved", {
      branch,
      source_sha: latestSha,
    });

    const treeItems = await github.getFullTree(config, latestSha);
    logInfo(definition.functionName, "filtered tree loaded", {
      branch,
      file_count: treeItems.length,
      first_paths: treeItems.slice(0, 5).map((item) => item.path),
    });

    const existing = await store.getBranchIndexStatus(config.domain, branch);
    const needsSync = existing.sourceSha !== latestSha ||
      existing.rowCount !== treeItems.length;

    logInfo(definition.functionName, "existing index status", {
      branch,
      existing_sha: existing.sourceSha,
      latest_sha: latestSha,
      existing_row_count: existing.rowCount,
      expected_file_count: treeItems.length,
      needs_sync: needsSync,
    });

    if (!needsSync) {
      return {
        status: "skipped",
        reason: "source SHA and row count unchanged",
        branch,
        source_sha: latestSha,
        row_count: existing.rowCount,
      };
    }

    const { successCount, failures, seenFilePaths } = await streamFetchAndUpsert({
      definition,
      config,
      github,
      sourceRepo,
      latestSha,
      treeItems,
      branch,
      store,
    });
    logInfo(definition.functionName, "stream fetch+upsert complete", {
      branch,
      successful_files: successCount,
      failure_count: failures.length,
    });

    const deletedStaleRows = failures.length === 0
      ? await store.deleteStaleRows(config.domain, branch, seenFilePaths)
      : 0;

    logInfo(definition.functionName, "stale rows cleanup completed", {
      branch,
      deleted_stale_rows: deletedStaleRows,
      skipped_stale_delete: failures.length > 0,
    });

    return {
      status: failures.length === 0 ? "ok" : "partial_failure",
      branch,
      source_sha: latestSha,
      scanned_files: treeItems.length,
      successful_files: successCount,
      failed_files: failures.length,
      deleted_stale_rows: deletedStaleRows,
      skipped_stale_delete: failures.length > 0,
      failures: failures.slice(0, MAX_FAILURES_IN_RESPONSE) as unknown as JsonValue,
      duration_seconds: Math.round((Date.now() - branchStartedAt) / 100) / 10,
    };
  } catch (error) {
    logError(definition.functionName, "branch sync failed", {
      branch,
      error: errorMessage(error),
    });
    return {
      status: "error",
      branch,
      error: errorMessage(error),
      duration_seconds: Math.round((Date.now() - branchStartedAt) / 100) / 10,
    };
  }
}

/**
 * Fetch files from raw.githubusercontent.com in concurrent sub-batches and
 * upsert each chunk to Supabase immediately instead of accumulating everything
 * in memory first. This keeps peak memory low and ensures partial progress is
 * persisted even if the Edge Function hits its wall-clock timeout.
 *
 * Concurrency is limited to RAW_FETCH_CONCURRENCY to stay well under GitHub's
 * secondary rate-limit thresholds while still completing large branches in time.
 */
const RAW_FETCH_CONCURRENCY = 8;

async function streamFetchAndUpsert(params: {
  definition: BuildshipCoreApiSyncDefinition;
  config: SyncConfig;
  github: GitHubClient;
  sourceRepo: string;
  latestSha: string;
  treeItems: GitHubTreeItem[];
  branch: string;
  store: IncidentKBStore;
}): Promise<{ successCount: number; failures: SyncFailure[]; seenFilePaths: Set<string> }> {
  const {
    definition,
    config,
    github,
    sourceRepo,
    latestSha,
    treeItems,
    branch,
    store,
  } = params;
  let successCount = 0;
  const failures: SyncFailure[] = [];
  const seenFilePaths = new Set<string>();

  for (let i = 0; i < treeItems.length; i += config.batchSize) {
    const chunk = treeItems.slice(i, i + config.batchSize);
    const rows: KBRow[] = [];

    for (let j = 0; j < chunk.length; j += RAW_FETCH_CONCURRENCY) {
      const concurrent = chunk.slice(j, j + RAW_FETCH_CONCURRENCY);
      const results = await Promise.allSettled(
        concurrent.map((item) =>
          github.getRawContent(config, branch, item.path).then((content) => ({
            domain: config.domain,
            branch,
            file_path: item.path,
            file_name: item.path.split("/").pop() ?? item.path,
            workflow_name: workflowNameFromPath(item.path),
            source_repo: sourceRepo,
            source_sha: latestSha,
            content,
          }))
        ),
      );

      for (let k = 0; k < results.length; k++) {
        const result = results[k];
        const item = concurrent[k];
        if (result.status === "fulfilled") {
          rows.push(result.value);
          seenFilePaths.add(item.path);
        } else {
          logError(definition.functionName, "failed to fetch file content", {
            branch,
            path: item.path,
            error: errorMessage(result.reason),
          });
          failures.push({ path: item.path, error: errorMessage(result.reason) });
        }
      }
    }

    if (rows.length > 0) {
      await store.upsertRows(rows, rows.length);
      successCount += rows.length;
      logInfo(definition.functionName, "chunk upserted", {
        branch,
        progress: `${Math.min(i + config.batchSize, treeItems.length)}/${treeItems.length}`,
        chunk_size: rows.length,
        total_written: successCount,
      });
    }
  }

  return { successCount, failures, seenFilePaths };
}

// ---------------------------------------------------------------------------
// HTTP server
// ---------------------------------------------------------------------------

export function serveBuildshipCoreApiSync(
  definition: BuildshipCoreApiSyncDefinition,
): void {
  let syncInProgress = false;
  let lastSyncResult: JsonObject | null = null;
  let lastSyncStartedAt: string | null = null;
  let lastSyncCompletedAt: string | null = null;

  function enqueueBackgroundSync(supabaseAdmin: SupabaseAdminClient): JsonObject {
    if (syncInProgress) {
      return {
        status: "already_running",
        running: true,
        last_sync_started_at: lastSyncStartedAt,
        last_sync_completed_at: lastSyncCompletedAt,
        last_result: lastSyncResult,
      };
    }

    syncInProgress = true;
    lastSyncStartedAt = new Date().toISOString();
    EdgeRuntime.waitUntil(runBackgroundSync(supabaseAdmin));

    return {
      status: "accepted",
      running: true,
      started_at: lastSyncStartedAt,
    };
  }

  async function runBackgroundSync(supabaseAdmin: SupabaseAdminClient): Promise<void> {
    try {
      console.log(`${definition.functionName} background sync started`);
      lastSyncResult = await syncBuildshipCoreApi(definition, supabaseAdmin);
      console.log(
        `${definition.functionName} background sync completed`,
        lastSyncResult,
      );
    } catch (error) {
      const message = errorMessage(error);
      lastSyncResult = { status: "error", error: message };
      console.error(`${definition.functionName} background sync failed`, error);
    } finally {
      syncInProgress = false;
      lastSyncCompletedAt = new Date().toISOString();
    }
  }

  function statusResponse(): JsonObject {
    return {
      status: "ok",
      running: syncInProgress,
      last_sync_started_at: lastSyncStartedAt,
      last_sync_completed_at: lastSyncCompletedAt,
      last_result: lastSyncResult,
    };
  }

  addEventListener("unhandledrejection", (event) => {
    console.error(
      `${definition.functionName} unhandled rejection`,
      event.reason,
    );
    event.preventDefault();
  });

  addEventListener("beforeunload", (event) => {
    console.log(
      `${definition.functionName} function shutting down`,
      (event as CustomEvent).detail?.reason,
    );
  });

  console.log(`${definition.functionName} function booted`);

  Deno.serve(async (req) => {
    try {
      const { data: ctx, error: authError } = await createSupabaseContext(
        req,
        { auth: `secret:${cronSecretKeyName()}` },
      );

      if (authError) {
        return jsonResponse(
          { error: authError.message, code: authError.code },
          authError.status,
        );
      }

      if (req.method === "GET") return jsonResponse(statusResponse());
      if (req.method !== "POST") {
        return jsonResponse({ error: "Method not allowed" }, 405);
      }

      return jsonResponse(enqueueBackgroundSync(ctx.supabaseAdmin), 202);
    } catch (error) {
      const message = errorMessage(error);
      console.error(`${definition.functionName} request failed`, error);
      return jsonResponse({ status: "error", error: message }, 500);
    }
  });
}
