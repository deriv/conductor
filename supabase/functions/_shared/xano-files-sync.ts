import "@supabase/functions-js/edge-runtime.d.ts";

import { createSupabaseContext } from "@supabase/server";
import { resolveGitHubToken } from "./github-app-auth.ts";
import {
  positiveIntEnv,
  readRequestedSource,
  readSyncSources,
  resolveOwnerRepo,
  runForEachSource,
  selectSources,
  sourceString,
  sourceStringList,
} from "./sync-sources.ts";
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
  owner: string;
  repo: string;
  branch: string;
  sourceDir: string;
  tableName: string;
  batchSize: number;
  fileExtensions: string[];
};

export type SyncEnvNames = {
  batchSize: string;
  tableName: string;
  /** Optional env var holding a comma-separated default list of file extensions (e.g. ".xs"). */
  fileExtensions?: string;
};

/**
 * Generic Xano source sync. Source repositories come from the JSON array env
 * var named by `sourcesEnv`, e.g.
 *
 *   [{"repo": "your-org/your-xano-repo", "branch": "main", "sourceDir": ""}]
 *
 * Per-entry keys: `repo` ("owner/name", required), `owner` (when `repo` has no
 * slash), `branch` (omit to use the GitHub default_branch), `sourceDir`
 * (restrict to a subdirectory), `fileExtensions` (array or comma list).
 */
export type XanoFilesSyncDefinition = {
  functionName: string;
  sourcesEnv: string;
  defaults: {
    tableName: string;
    batchSize: number;
    /** File extensions to sync. Defaults to [".xs"] when omitted. */
    fileExtensions?: string[];
  };
  env: SyncEnvNames;
};

type XanoFileRow = {
  file_name: string;
  source_repo: string;
  source_branch: string;
  source_sha: string;
  raw_content: string;
};

type SyncFailure = { path: string; error: string };
type IndexStatus = { sourceSha: string | null; rowCount: number };
type SupabaseAdminClient = SupabaseClient<any, "public", any>;

// ---------------------------------------------------------------------------
// Constants
// ---------------------------------------------------------------------------

const MAX_FAILURES_IN_RESPONSE = 20;
const GITHUB_API_ORIGIN = "https://api.github.com";
const GITHUB_API_VERSION = "2022-11-28";
const GITHUB_USER_AGENT = "conductor-xano-files-sync";

// Name of the secret key in Project Settings -> API Keys that callers must present.
// Override locally with CRON_SECRET_KEY_NAME=default if your local Supabase
// runtime exposes the secret key under the default key name.
const DEFAULT_CRON_SECRET_KEY_NAME = "cron";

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

function readConfigs(definition: XanoFilesSyncDefinition): SyncConfig[] {
  const batchSize = positiveIntEnv(
    definition.env.batchSize,
    definition.defaults.batchSize,
  );
  const tableName = optionalEnv(
    definition.env.tableName,
    definition.defaults.tableName,
  );
  const builtinExtensions = definition.defaults.fileExtensions ?? [".xs"];
  const defaultExtensions = definition.env.fileExtensions
    ? optionalEnv(definition.env.fileExtensions, builtinExtensions.join(","))
      .split(",")
      .map((ext) => ext.trim())
      .filter(Boolean)
    : builtinExtensions;

  return readSyncSources(definition.sourcesEnv).map((entry, index) => {
    const { owner, repo } = resolveOwnerRepo(
      entry,
      definition.sourcesEnv,
      index,
    );
    return {
      owner,
      repo,
      branch: sourceString(entry, "branch"),
      sourceDir: sourceString(entry, "sourceDir").replace(/\/+$/, ""),
      tableName,
      batchSize,
      fileExtensions: sourceStringList(
        entry,
        "fileExtensions",
        defaultExtensions,
      ),
    };
  });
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

// ---------------------------------------------------------------------------
// GitHub client
// ---------------------------------------------------------------------------

class GitHubClient {
  constructor(private readonly token: string) {}

  async getLatestCommitSha(config: SyncConfig): Promise<string> {
    const commit = await this.fetchJson<{ sha: string }>(
      `/repos/${config.owner}/${config.repo}/commits/${
        encodeURIComponent(config.branch)
      }`,
    );
    return commit.sha;
  }

  async getDefaultBranch(config: Pick<SyncConfig, "owner" | "repo">): Promise<string> {
    const repo = await this.fetchJson<{ default_branch?: string }>(
      `/repos/${config.owner}/${config.repo}`,
    );
    const branch = repo.default_branch?.trim() ?? "";
    if (!branch) {
      throw new Error(
        `GitHub repository ${config.owner}/${config.repo} has no default_branch`,
      );
    }
    return branch;
  }

  async getFilesTree(
    config: SyncConfig,
    commitSha: string,
  ): Promise<GitHubTreeItem[]> {
    const tree = await this.fetchJson<GitHubTreeResponse>(
      `/repos/${config.owner}/${config.repo}/git/trees/${commitSha}?recursive=1`,
    );

    if (tree.truncated) {
      throw new Error(
        "GitHub tree response was truncated; cannot safely sync all files",
      );
    }

    return tree.tree.filter((item) => {
      if (item.type !== "blob") return false;
      if (!config.fileExtensions.some((ext) => item.path.endsWith(ext))) {
        return false;
      }
      if (config.sourceDir) return item.path.startsWith(`${config.sourceDir}/`);
      return true;
    });
  }

  async getBlobText(blobUrl: string): Promise<string> {
    this.assertGitHubApiUrl(blobUrl);

    const blob = await this.fetchJson<{ content: string; encoding: string }>(
      blobUrl,
      true,
    );

    if (blob.encoding !== "base64") {
      throw new Error(`Unsupported GitHub blob encoding: ${blob.encoding}`);
    }

    return decodeBase64Utf8(blob.content);
  }

  private assertGitHubApiUrl(url: string): void {
    let parsedUrl: URL;
    try {
      parsedUrl = new URL(url);
    } catch (_error) {
      throw new Error(`Rejected invalid GitHub API URL: ${url}`);
    }

    if (parsedUrl.origin !== GITHUB_API_ORIGIN) {
      throw new Error(
        `Rejected unexpected GitHub API URL origin: ${parsedUrl.origin}`,
      );
    }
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

function decodeBase64Utf8(content: string): string {
  const normalized = content.replace(/\s/g, "");
  const binary = atob(normalized);
  const bytes = new Uint8Array(binary.length);

  for (let index = 0; index < binary.length; index += 1) {
    bytes[index] = binary.charCodeAt(index);
  }

  return new TextDecoder().decode(bytes);
}

// ---------------------------------------------------------------------------
// Supabase store
// ---------------------------------------------------------------------------

export function staleFileNames(
  existing: Array<{ source_repo: string; file_name: string }>,
  currentFileNames: Set<string>,
  sourceRepo: string,
): string[] {
  return existing
    .filter((row) => row.source_repo === sourceRepo)
    .map((row) => row.file_name)
    .filter((fileName) => !currentFileNames.has(fileName));
}

class XanoFilesStore {
  constructor(
    private readonly client: SupabaseAdminClient,
    private readonly tableName: string,
    private readonly sourceRepo: string,
  ) {}

  async getIndexStatus(): Promise<IndexStatus> {
    const { count, data, error } = await this.client
      .from(this.tableName)
      .select("source_sha", { count: "exact" })
      .eq("source_repo", this.sourceRepo)
      .limit(1);

    if (error) {
      throw new Error(
        `Failed to read ${this.tableName}: ${errorMessage(error)}`,
      );
    }

    const rows = (data ?? []) as Array<{ source_sha?: string | null }>;
    return {
      sourceSha: rows[0]?.source_sha ?? null,
      rowCount: count ?? rows.length,
    };
  }

  async upsertRows(rows: XanoFileRow[], batchSize: number): Promise<void> {
    for (let index = 0; index < rows.length; index += batchSize) {
      const batch = rows.slice(index, index + batchSize);
      const { error } = await this.client
        .from(this.tableName)
        .upsert(batch, { onConflict: "source_repo,file_name" });

      if (error) {
        throw new Error(
          `Failed to upsert ${batch.length} rows into ${this.tableName}: ${
            errorMessage(error)
          }`,
        );
      }
    }
  }

  async deleteStaleRows(currentFileNames: Set<string>): Promise<number> {
    const { data, error } = await this.client
      .from(this.tableName)
      .select("file_name")
      .eq("source_repo", this.sourceRepo);

    if (error) {
      throw new Error(
        `Failed to list existing rows in ${this.tableName}: ${
          errorMessage(error)
        }`,
      );
    }

    const rows = (data ?? []) as Array<{ file_name: string }>;
    const stale = staleFileNames(
      rows.map((row) => ({ source_repo: this.sourceRepo, file_name: row.file_name })),
      currentFileNames,
      this.sourceRepo,
    );

    await this.deleteFiles(stale);
    return stale.length;
  }

  private async deleteFiles(fileNames: string[]): Promise<void> {
    for (const fileName of fileNames) {
      const { error } = await this.client
        .from(this.tableName)
        .delete()
        .eq("source_repo", this.sourceRepo)
        .eq("file_name", fileName);

      if (error) {
        throw new Error(
          `Failed to delete stale row ${fileName} from ${this.tableName}: ${
            errorMessage(error)
          }`,
        );
      }
    }
  }
}

// ---------------------------------------------------------------------------
// Sync logic
// ---------------------------------------------------------------------------

async function syncXanoFiles(
  definition: XanoFilesSyncDefinition,
  supabaseAdmin: SupabaseAdminClient,
  requestedSource: string | null,
): Promise<JsonObject> {
  const startedAt = Date.now();
  const configs = selectSources(
    readConfigs(definition),
    requestedSource,
    (config) => [`${config.owner}/${config.repo}`, config.repo],
  );

  if (configs.length === 0) {
    return {
      status: "skipped",
      reason: requestedSource
        ? `no configured source matches ${requestedSource}`
        : `${definition.sourcesEnv} has no sources configured`,
      sources: [],
    };
  }

  const { status, sources } = await runForEachSource(
    configs,
    (config) => `${config.owner}/${config.repo}`,
    (config) => syncXanoSource(definition, config, supabaseAdmin),
    (source, error) =>
      logError(definition.functionName, "source sync failed", {
        source,
        error: errorMessage(error),
      }),
  );

  return {
    status,
    source_count: sources.length,
    sources: sources as unknown as JsonValue,
    duration_seconds: Math.round((Date.now() - startedAt) / 100) / 10,
  };
}

async function syncXanoSource(
  definition: XanoFilesSyncDefinition,
  config: SyncConfig,
  supabaseAdmin: SupabaseAdminClient,
): Promise<JsonObject> {
  const startedAt = Date.now();
  const sourceRepo = `${config.owner}/${config.repo}`;
  const github = new GitHubClient(await resolveGitHubToken(config.owner));
  if (!config.branch) {
    config.branch = await github.getDefaultBranch(config);
  }
  const store = new XanoFilesStore(
    supabaseAdmin,
    config.tableName,
    sourceRepo,
  );

  logInfo(definition.functionName, "sync config loaded", {
    source_repo: sourceRepo,
    branch: config.branch,
    source_dir: config.sourceDir || "(entire repo)",
    table_name: config.tableName,
    batch_size: config.batchSize,
  });

  const latestSha = await github.getLatestCommitSha(config);
  logInfo(definition.functionName, "latest commit resolved", {
    branch: config.branch,
    source_sha: latestSha,
  });

  const treeItems = await github.getFilesTree(config, latestSha);
  logInfo(definition.functionName, "filtered tree loaded", {
    branch: config.branch,
    file_count: treeItems.length,
    first_paths: treeItems.slice(0, 5).map((item) => item.path),
  });

  const existing = await store.getIndexStatus();
  const needsSync = existing.sourceSha !== latestSha ||
    existing.rowCount !== treeItems.length;

  logInfo(definition.functionName, "existing index status loaded", {
    existing_sha: existing.sourceSha,
    latest_sha: latestSha,
    existing_row_count: existing.rowCount,
    expected_file_count: treeItems.length,
    needs_sync: needsSync,
  });

  if (!needsSync) {
    logInfo(
      definition.functionName,
      "sync skipped because source SHA and row count are current",
      {
        branch: config.branch,
        source_sha: latestSha,
        row_count: existing.rowCount,
      },
    );
    return {
      status: "skipped",
      reason: "source SHA and row count unchanged",
      source_repo: sourceRepo,
      source_branch: config.branch,
      source_sha: latestSha,
      row_count: existing.rowCount,
    };
  }

  const { rows, failures } = await buildFileRows({
    definition,
    config,
    github,
    sourceRepo,
    latestSha,
    treeItems,
  });

  logInfo(definition.functionName, "rows built", {
    row_count: rows.length,
    failure_count: failures.length,
    failures: failures.slice(0, MAX_FAILURES_IN_RESPONSE),
  });

  await store.upsertRows(rows, config.batchSize);
  logInfo(definition.functionName, "rows upserted", {
    row_count: rows.length,
    table_name: config.tableName,
  });

  const deletedStaleRows = failures.length === 0
    ? await store.deleteStaleRows(new Set(rows.map((row) => row.file_name)))
    : 0;

  logInfo(definition.functionName, "stale rows cleanup completed", {
    deleted_stale_rows: deletedStaleRows,
    skipped_stale_delete: failures.length > 0,
  });

  return {
    status: failures.length === 0 ? "ok" : "partial_failure",
    source_repo: sourceRepo,
    source_branch: config.branch,
    source_sha: latestSha,
    scanned_files: treeItems.length,
    successful_files: rows.length,
    failed_files: failures.length,
    deleted_stale_rows: deletedStaleRows,
    skipped_stale_delete: failures.length > 0,
    failures: failures.slice(
      0,
      MAX_FAILURES_IN_RESPONSE,
    ) as unknown as JsonValue,
    duration_seconds: Math.round((Date.now() - startedAt) / 100) / 10,
  };
}

// How many blob fetches to run in parallel. Keeps wall-clock time well under
// the 150 s Edge Function limit even for large repos (e.g. 376 files ÷ 20
// concurrency ≈ 19 batches × ~350 ms = ~7 s vs ~130 s sequential).
const FETCH_CONCURRENCY = 20;

async function buildFileRows(params: {
  definition: XanoFilesSyncDefinition;
  config: SyncConfig;
  github: GitHubClient;
  sourceRepo: string;
  latestSha: string;
  treeItems: GitHubTreeItem[];
}): Promise<{ rows: XanoFileRow[]; failures: SyncFailure[] }> {
  const rows: XanoFileRow[] = [];
  const failures: SyncFailure[] = [];

  for (let i = 0; i < params.treeItems.length; i += FETCH_CONCURRENCY) {
    const batch = params.treeItems.slice(i, i + FETCH_CONCURRENCY);
    const results = await Promise.allSettled(
      batch.map((item) => params.github.getBlobText(item.url)),
    );

    for (let j = 0; j < batch.length; j += 1) {
      const item = batch[j];
      const result = results[j];

      if (result.status === "fulfilled") {
        rows.push({
          file_name: item.path,
          source_repo: params.sourceRepo,
          source_branch: params.config.branch,
          source_sha: params.latestSha,
          raw_content: result.value,
        });
      } else {
        logError(params.definition.functionName, "failed to fetch file blob", {
          path: item.path,
          error: errorMessage(result.reason),
        });
        failures.push({ path: item.path, error: errorMessage(result.reason) });
      }
    }
  }

  return { rows, failures };
}

// ---------------------------------------------------------------------------
// HTTP server
// ---------------------------------------------------------------------------

export function serveXanoFilesSync(definition: XanoFilesSyncDefinition): void {
  let syncInProgress = false;
  let lastSyncResult: JsonObject | null = null;
  let lastSyncStartedAt: string | null = null;
  let lastSyncCompletedAt: string | null = null;

  function enqueueBackgroundSync(
    supabaseAdmin: SupabaseAdminClient,
    requestedSource: string | null,
  ): JsonObject {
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
    EdgeRuntime.waitUntil(runBackgroundSync(supabaseAdmin, requestedSource));

    return {
      status: "accepted",
      running: true,
      started_at: lastSyncStartedAt,
      requested_source: requestedSource,
    };
  }

  async function runBackgroundSync(
    supabaseAdmin: SupabaseAdminClient,
    requestedSource: string | null,
  ): Promise<void> {
    try {
      console.log(`${definition.functionName} background sync started`);
      lastSyncResult = await syncXanoFiles(
        definition,
        supabaseAdmin,
        requestedSource,
      );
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
      // Clone before auth so the optional {"source": ...} body stays readable.
      const bodyRequest = req.clone();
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

      const requestedSource = await readRequestedSource(bodyRequest);
      return jsonResponse(
        enqueueBackgroundSync(ctx.supabaseAdmin, requestedSource),
        202,
      );
    } catch (error) {
      const message = errorMessage(error);
      console.error(`${definition.functionName} request failed`, error);
      return jsonResponse({ status: "error", error: message }, 500);
    }
  });
}

if (import.meta.main) {
  const existing = [
    { source_repo: "your-org/your-xano-repo-a", file_name: "api/a.xs" },
    { source_repo: "your-org/your-xano-repo-a", file_name: "api/gone.xs" },
    { source_repo: "your-org/your-xano-repo-b", file_name: "api/a.xs" },
  ];
  const stale = staleFileNames(
    existing,
    new Set(["api/a.xs"]),
    "your-org/your-xano-repo-a",
  );
  if (stale.length !== 1 || stale[0] !== "api/gone.xs") {
    throw new Error("xano-files-sync staleFileNames self-check failed");
  }
  console.log("xano-files-sync self-check ok");
}
