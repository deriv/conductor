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
  owner: string;
  repo: string;
  branch: string;
  tableName: string;
  batchSize: number;
};

export type SyncEnvNames = {
  batchSize: string;
  githubOwner: string;
  githubRepo: string;
  githubBranch: string;
  tableName: string;
};

export type M2MAuthSyncDefinition = {
  functionName: string;
  defaultConfig: SyncConfig;
  env: SyncEnvNames;
};

type M2MAuthFileRow = {
  source_repo: string;
  file_name: string;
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
const GITHUB_USER_AGENT = "conductor-m2m-auth-sync";

const DEFAULT_CRON_SECRET_KEY_NAME = "cron";

// ---------------------------------------------------------------------------
// File filtering
//
// Included paths from the configured M2M auth repository (default layout):
//   - README.md                              root documentation
//   - lambda/<name>/index.js                 Lambda handler source
//   - script/<name>.{js,md}                  scope/claim/owner scripts + README
//   - template/**/*.yml                      CloudFormation templates
//   - doc/{architecture,deployment,go}/**/*.{md,go}  integration docs
//
// Excluded:
//   - test/           unit tests and fixtures
//   - package.json / package-lock.json       dependency manifests
//   - .github/        CI/CD workflows
//   - jest.config.js  test runner config
//   - Makefile        build config
//   - doc/xano/       image-heavy Xano integration (not text-useful)
//   - doc/buildship/  image-heavy BuildShip integration
//   - doc/pages/      static HTML
//   - doc/ts/         TypeScript integration samples
// ---------------------------------------------------------------------------

function shouldIndex(item: GitHubTreeItem): boolean {
  if (item.type !== "blob") return false;

  const { path } = item;

  // Root README
  if (path === "README.md") return true;

  // Lambda entry points only — exclude package.json / package-lock.json
  if (/^lambda\/[^/]+\/index\.js$/.test(path)) return true;

  // Core scripts: direct children of script/ with .js or .md extension
  if (/^script\/[^/]+\.(js|md)$/.test(path)) return true;

  // CloudFormation templates (all .yml under template/)
  if (path.startsWith("template/") && path.endsWith(".yml")) return true;

  // Documentation: architecture, deployment, and Go integration only
  if (/^doc\/(architecture|deployment|go)\/.*\.(md|go)$/.test(path)) return true;

  return false;
}

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

function requiredEnv(name: string): string {
  const value = Deno.env.get(name);
  if (!value) throw new Error(`Missing required environment variable: ${name}`);
  return value;
}

function optionalEnv(name: string, fallback: string): string {
  return Deno.env.get(name) ?? fallback;
}

function cronSecretKeyName(): string {
  return optionalEnv("CRON_SECRET_KEY_NAME", DEFAULT_CRON_SECRET_KEY_NAME);
}

function readConfig(definition: M2MAuthSyncDefinition): SyncConfig {
  const batchSize = Number(
    optionalEnv(
      definition.env.batchSize,
      String(definition.defaultConfig.batchSize),
    ),
  );

  return {
    owner: optionalEnv(
      definition.env.githubOwner,
      definition.defaultConfig.owner,
    ),
    repo: optionalEnv(definition.env.githubRepo, definition.defaultConfig.repo),
    branch: optionalEnv(
      definition.env.githubBranch,
      definition.defaultConfig.branch,
    ),
    tableName: optionalEnv(
      definition.env.tableName,
      definition.defaultConfig.tableName,
    ),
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

    return tree.tree.filter(shouldIndex);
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

class M2MAuthStore {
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

  async upsertRows(
    rows: M2MAuthFileRow[],
    batchSize: number,
  ): Promise<void> {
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

  async deleteStaleRows(currentFilePaths: Set<string>): Promise<number> {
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
    const staleFilePaths = rows
      .map((row) => row.file_name)
      .filter((filePath) => !currentFilePaths.has(filePath));

    await this.deleteFiles(staleFilePaths);
    return staleFilePaths.length;
  }

  private async deleteFiles(filePaths: string[]): Promise<void> {
    for (const filePath of filePaths) {
      const { error } = await this.client
        .from(this.tableName)
        .delete()
        .eq("source_repo", this.sourceRepo)
        .eq("file_name", filePath);

      if (error) {
        throw new Error(
          `Failed to delete stale row ${filePath} from ${this.tableName}: ${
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

async function syncM2MAuth(
  definition: M2MAuthSyncDefinition,
  supabaseAdmin: SupabaseAdminClient,
): Promise<JsonObject> {
  const startedAt = Date.now();
  const config = readConfig(definition);
  const sourceRepo = `${config.owner}/${config.repo}`;
  const github = new GitHubClient(await resolveGitHubToken(config.owner));
  const store = new M2MAuthStore(supabaseAdmin, config.tableName, sourceRepo);

  logInfo(definition.functionName, "sync config loaded", {
    source_repo: sourceRepo,
    branch: config.branch,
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
        source_repo: sourceRepo,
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

// Run up to 20 blob fetches in parallel to stay well under the 150 s Edge
// Function limit even for repos with tens of source files.
const FETCH_CONCURRENCY = 20;

async function buildFileRows(params: {
  definition: M2MAuthSyncDefinition;
  config: SyncConfig;
  github: GitHubClient;
  sourceRepo: string;
  latestSha: string;
  treeItems: GitHubTreeItem[];
}): Promise<{ rows: M2MAuthFileRow[]; failures: SyncFailure[] }> {
  const rows: M2MAuthFileRow[] = [];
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
          source_repo: params.sourceRepo,
          file_name: item.path,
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

export function serveM2MAuthSync(
  definition: M2MAuthSyncDefinition,
): void {
  let syncInProgress = false;
  let lastSyncResult: JsonObject | null = null;
  let lastSyncStartedAt: string | null = null;
  let lastSyncCompletedAt: string | null = null;

  function enqueueBackgroundSync(
    supabaseAdmin: SupabaseAdminClient,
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
    EdgeRuntime.waitUntil(runBackgroundSync(supabaseAdmin));

    return {
      status: "accepted",
      running: true,
      started_at: lastSyncStartedAt,
    };
  }

  async function runBackgroundSync(
    supabaseAdmin: SupabaseAdminClient,
  ): Promise<void> {
    try {
      console.log(`${definition.functionName} background sync started`);
      lastSyncResult = await syncM2MAuth(definition, supabaseAdmin);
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
