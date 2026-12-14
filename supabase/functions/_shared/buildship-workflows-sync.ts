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
  branches: string[];
  workflowsDirPath: string;
  tableName: string;
  batchSize: number;
};

type WorkflowRow = {
  branch: string;
  file_name: string;
  workflow_name: string;
  workflow_id: string;
  source_repo: string;
  source_branch: string;
  source_sha: string;
  optimized_content: string;
  nodes: Array<{ name: string; id: string; type: string }>;
};

type SyncFailure = { path: string; error: string };
type BranchIndexStatus = { sourceSha: string | null; rowCount: number };
type SupabaseAdminClient = SupabaseClient<any, "public", any>;

const MAX_FAILURES_IN_RESPONSE = 20;
const GITHUB_API_ORIGIN = "https://api.github.com";
const GITHUB_API_VERSION = "2022-11-28";
const GITHUB_USER_AGENT = "conductor-buildship-workflows-sync";
const DEFAULT_CRON_SECRET_KEY_NAME = "cron";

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

function readConfig(): SyncConfig {
  const batchSize = Number(optionalEnv("BUILDSHIP_SYNC_BATCH_SIZE", "25"));
  const branches = optionalEnv(
    "BUILDSHIP_SUPPORTED_BRANCHES",
    "main",
  )
    .split(",")
    .map((branch) => branch.trim())
    .filter((branch) => branch.length > 0);

  return {
    owner: optionalEnv("BUILDSHIP_GITHUB_OWNER", "your-org"),
    repo: optionalEnv("BUILDSHIP_GITHUB_REPO", "your-api-repo"),
    branches,
    workflowsDirPath: optionalEnv("BUILDSHIP_WORKFLOWS_DIR_PATH", "workflows")
      .replace(/\/+$/, ""),
    tableName: optionalEnv(
      "BUILDSHIP_SUPABASE_TABLE",
      "buildship_workflow_files",
    ),
    batchSize: Number.isFinite(batchSize) && batchSize > 0 ? batchSize : 25,
  };
}

function jsonResponse(body: JsonObject, status = 200): Response {
  return new Response(JSON.stringify(body, null, 2), {
    status,
    headers: { "content-type": "application/json" },
  });
}

function logInfo(message: string, details: Record<string, unknown> = {}): void {
  console.log(`[sync-buildship-workflows] ${message}`, details);
}

function logError(
  message: string,
  details: Record<string, unknown> = {},
): void {
  console.error(`[sync-buildship-workflows] ${message}`, details);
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

class GitHubClient {
  constructor(private readonly token: string) {}

  async getLatestCommitSha(
    config: SyncConfig,
    branch: string,
  ): Promise<string> {
    const commit = await this.fetchJson<{ sha: string }>(
      `/repos/${config.owner}/${config.repo}/commits/${
        encodeURIComponent(branch)
      }`,
    );
    return commit.sha;
  }

  async getWorkflowTree(
    config: SyncConfig,
    commitSha: string,
  ): Promise<GitHubTreeItem[]> {
    const tree = await this.fetchJson<GitHubTreeResponse>(
      `/repos/${config.owner}/${config.repo}/git/trees/${commitSha}?recursive=1`,
    );

    if (tree.truncated) {
      throw new Error(
        "GitHub tree response was truncated; cannot safely sync all workflows",
      );
    }

    const workflowsPrefix = `${config.workflowsDirPath}/`;
    return tree.tree.filter((item) =>
      item.type === "blob" &&
      item.path.startsWith(workflowsPrefix) &&
      item.path.endsWith("/nodes.json")
    );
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
    const parsedUrl = new URL(url);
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

function optimizeBuildshipJson(data: JsonValue): string {
  if (Array.isArray(data)) {
    return JSON.stringify(data);
  }

  if (!isRecord(data)) {
    return JSON.stringify({ error: `Unsupported data type: ${typeof data}` });
  }

  const optimizedData = structuredClone(data);
  for (
    const key of [
      "nodeIdToLabel",
      "hash",
      "hashVersion",
      "gitIntegrationVersion",
      "collectionPath",
      "syncableChangeAt",
    ]
  ) {
    delete optimizedData[key];
  }

  for (const key of ["stickyNotes", "testExamples", "edges", "env"]) {
    if (!optimizedData[key]) delete optimizedData[key];
  }

  return JSON.stringify(optimizedData);
}

function extractNodesSummary(
  data: JsonValue,
): Array<{ name: string; id: string; type: string }> {
  const nodes = isRecord(data) ? data.nodes : Array.isArray(data) ? data : [];
  if (!Array.isArray(nodes)) return [];

  return nodes.filter(isRecord).map((node) => ({
    name: stringValue(node.name, stringValue(node.label, "Unnamed")),
    id: stringValue(node.id),
    type: stringValue(node.type, "unknown"),
  }));
}

function isRecord(value: JsonValue | unknown): value is JsonObject {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function stringValue(value: JsonValue | undefined, fallback = ""): string {
  return typeof value === "string" ? value : fallback;
}

function workflowFolderFromNodesPath(path: string): string {
  return path.replace(/\/nodes\.json$/, "");
}

function workflowSlugFromFolder(folderPath: string): string {
  const segments = folderPath.split("/");
  return segments[segments.length - 1] ?? folderPath;
}

function workflowNameFromSlug(slug: string): string {
  const parts = slug.split("-").filter((part) => part.length > 0);
  const lastPart = parts[parts.length - 1];

  if (
    parts.length > 1 &&
    lastPart &&
    lastPart.length <= 6 &&
    /[A-Z0-9]/.test(lastPart)
  ) {
    parts.pop();
  }

  return parts.length > 0 ? parts.join(" ") : slug;
}

class BuildShipWorkflowStore {
  constructor(
    private readonly client: SupabaseAdminClient,
    private readonly tableName: string,
  ) {}

  async getBranchIndexStatus(branch: string): Promise<BranchIndexStatus> {
    const { count, data, error } = await this.client
      .from(this.tableName)
      .select("source_sha", { count: "exact" })
      .eq("branch", branch)
      .limit(1);

    if (error) {
      throw new Error(
        `Failed to read ${this.tableName} for branch ${branch}: ${
          errorMessage(error)
        }`,
      );
    }

    const rows = (data ?? []) as Array<{ source_sha?: string | null }>;
    return {
      sourceSha: rows[0]?.source_sha ?? null,
      rowCount: count ?? rows.length,
    };
  }

  async upsertRows(rows: WorkflowRow[], batchSize: number): Promise<void> {
    for (let index = 0; index < rows.length; index += batchSize) {
      const batch = rows.slice(index, index + batchSize);
      const { error } = await this.client
        .from(this.tableName)
        .upsert(batch, { onConflict: "branch,file_name" });

      if (error) {
        throw new Error(
          `Failed to upsert ${batch.length} workflow rows into ${this.tableName}: ${
            errorMessage(error)
          }`,
        );
      }
    }
  }

  async deleteStaleRows(
    branch: string,
    currentFileNames: Set<string>,
  ): Promise<number> {
    const { data, error } = await this.client
      .from(this.tableName)
      .select("file_name")
      .eq("branch", branch);

    if (error) {
      throw new Error(
        `Failed to list existing workflow rows in ${this.tableName} for branch ${branch}: ${
          errorMessage(error)
        }`,
      );
    }

    const rows = (data ?? []) as Array<{ file_name: string }>;
    const staleFileNames = rows
      .map((row) => row.file_name)
      .filter((fileName) => !currentFileNames.has(fileName));

    await this.deleteFiles(branch, staleFileNames);
    return staleFileNames.length;
  }

  private async deleteFiles(
    branch: string,
    fileNames: string[],
  ): Promise<void> {
    for (const fileName of fileNames) {
      const { error } = await this.client
        .from(this.tableName)
        .delete()
        .eq("branch", branch)
        .eq("file_name", fileName);

      if (error) {
        throw new Error(
          `Failed to delete stale workflow row ${fileName} from ${this.tableName}: ${
            errorMessage(error)
          }`,
        );
      }
    }
  }
}

async function syncBuildShipWorkflows(
  supabaseAdmin: SupabaseAdminClient,
): Promise<JsonObject> {
  const startedAt = Date.now();
  const config = readConfig();
  const sourceRepo = `${config.owner}/${config.repo}`;
  const github = new GitHubClient(await resolveGitHubToken(config.owner));
  const store = new BuildShipWorkflowStore(supabaseAdmin, config.tableName);
  const branchResults: JsonObject[] = [];

  logInfo("sync config loaded", {
    source_repo: sourceRepo,
    branches: config.branches,
    workflows_dir_path: config.workflowsDirPath,
    table_name: config.tableName,
    batch_size: config.batchSize,
  });

  for (const branch of config.branches) {
    branchResults.push(
      await syncBranch({
        config,
        github,
        sourceRepo,
        store,
        branch,
      }),
    );
  }

  return {
    status:
      branchResults.some((result) =>
          result.status === "error" || result.status === "partial_failure"
        )
        ? "partial_failure"
        : "ok",
    source_repo: sourceRepo,
    branches: branchResults as unknown as JsonValue,
    duration_seconds: Math.round((Date.now() - startedAt) / 100) / 10,
  };
}

async function syncBranch(params: {
  config: SyncConfig;
  github: GitHubClient;
  sourceRepo: string;
  store: BuildShipWorkflowStore;
  branch: string;
}): Promise<JsonObject> {
  const branchStartedAt = Date.now();
  logInfo("branch sync started", {
    branch: params.branch,
    source_repo: params.sourceRepo,
  });

  try {
    const latestSha = await params.github.getLatestCommitSha(
      params.config,
      params.branch,
    );
    logInfo("latest branch commit resolved", {
      branch: params.branch,
      source_sha: latestSha,
    });

    const treeItems = await params.github.getWorkflowTree(
      params.config,
      latestSha,
    );
    logInfo("workflow tree loaded", {
      branch: params.branch,
      workflow_file_count: treeItems.length,
      first_paths: treeItems.slice(0, 5).map((item) => item.path),
    });

    const existingIndex = await params.store.getBranchIndexStatus(
      params.branch,
    );
    const needsSync = existingIndex.sourceSha !== latestSha ||
      existingIndex.rowCount !== treeItems.length;
    logInfo("existing indexed branch status loaded", {
      branch: params.branch,
      existing_sha: existingIndex.sourceSha,
      latest_sha: latestSha,
      existing_row_count: existingIndex.rowCount,
      expected_workflow_count: treeItems.length,
      needs_sync: needsSync,
    });

    if (!needsSync) {
      logInfo(
        "branch sync skipped because source SHA and row count are current",
        {
          branch: params.branch,
          source_sha: latestSha,
          row_count: existingIndex.rowCount,
        },
      );
      return {
        status: "skipped",
        reason: "source SHA and row count unchanged",
        branch: params.branch,
        source_sha: latestSha,
        row_count: existingIndex.rowCount,
      };
    }

    const { rows, failures } = await buildWorkflowRows({
      ...params,
      latestSha,
      treeItems,
    });
    logInfo("workflow rows built", {
      branch: params.branch,
      row_count: rows.length,
      failure_count: failures.length,
      first_files: rows.slice(0, 5).map((row) => row.file_name),
      failures: failures.slice(0, MAX_FAILURES_IN_RESPONSE),
    });

    await params.store.upsertRows(rows, params.config.batchSize);
    logInfo("workflow rows upserted", {
      branch: params.branch,
      row_count: rows.length,
      table_name: params.config.tableName,
    });

    const deletedStaleRows = failures.length === 0
      ? await params.store.deleteStaleRows(
        params.branch,
        new Set(rows.map((row) => row.file_name)),
      )
      : 0;
    logInfo("stale rows cleanup completed", {
      branch: params.branch,
      deleted_stale_rows: deletedStaleRows,
      skipped_stale_delete: failures.length > 0,
    });

    return {
      status: failures.length === 0 ? "ok" : "partial_failure",
      branch: params.branch,
      source_sha: latestSha,
      scanned_files: treeItems.length,
      successful_workflows: rows.length,
      failed_files: failures.length,
      deleted_stale_rows: deletedStaleRows,
      skipped_stale_delete: failures.length > 0,
      failures: failures.slice(
        0,
        MAX_FAILURES_IN_RESPONSE,
      ) as unknown as JsonValue,
      duration_seconds: Math.round((Date.now() - branchStartedAt) / 100) / 10,
    };
  } catch (error) {
    logError("branch sync failed", {
      branch: params.branch,
      error: errorMessage(error),
    });
    return {
      status: "error",
      branch: params.branch,
      error: errorMessage(error),
      duration_seconds: Math.round((Date.now() - branchStartedAt) / 100) / 10,
    };
  }
}

async function buildWorkflowRows(params: {
  config: SyncConfig;
  github: GitHubClient;
  sourceRepo: string;
  latestSha: string;
  treeItems: GitHubTreeItem[];
  branch: string;
}): Promise<{ rows: WorkflowRow[]; failures: SyncFailure[] }> {
  const rows: WorkflowRow[] = [];
  const failures: SyncFailure[] = [];

  for (const item of params.treeItems) {
    try {
      rows.push(...await buildWorkflowRowsForItem(params, item));
    } catch (error) {
      logError("failed to build workflow row from file", {
        branch: params.branch,
        path: item.path,
        error: errorMessage(error),
      });
      failures.push({
        path: item.path,
        error: errorMessage(error),
      });
    }
  }

  return { rows, failures };
}

async function buildWorkflowRowsForItem(
  params: {
    github: GitHubClient;
    sourceRepo: string;
    latestSha: string;
    branch: string;
  },
  item: GitHubTreeItem,
): Promise<WorkflowRow[]> {
  const rawText = await params.github.getBlobText(item.url);
  const json = JSON.parse(rawText) as JsonValue;
  const folderPath = workflowFolderFromNodesPath(item.path);
  const workflowSlug = workflowSlugFromFolder(folderPath);
  const nodes = Array.isArray(json)
    ? json
    : isRecord(json) && Array.isArray(json.nodes)
    ? json.nodes
    : null;

  if (!nodes) {
    throw new Error(
      `Expected ${item.path} to contain a node array or an object with a nodes array`,
    );
  }

  if (nodes.length === 0) {
    logInfo("workflow nodes file contained no nodes", {
      branch: params.branch,
      path: item.path,
      json_type: Array.isArray(json) ? "array" : typeof json,
    });
  }

  return [
    buildWorkflowRow({
      data: nodes as JsonValue,
      fileName: folderPath,
      workflowName: workflowNameFromSlug(workflowSlug),
      workflowId: workflowSlug,
      sourceRepo: params.sourceRepo,
      latestSha: params.latestSha,
      branch: params.branch,
    }),
  ];
}

function buildWorkflowRow(params: {
  data: JsonValue;
  fileName: string;
  workflowName: string;
  workflowId: string;
  sourceRepo: string;
  latestSha: string;
  branch: string;
}): WorkflowRow {
  return {
    branch: params.branch,
    file_name: params.fileName,
    workflow_name: params.workflowName,
    workflow_id: params.workflowId,
    source_repo: params.sourceRepo,
    source_branch: params.branch,
    source_sha: params.latestSha,
    optimized_content: optimizeBuildshipJson(params.data),
    nodes: extractNodesSummary(params.data),
  };
}

export function serveBuildShipWorkflowsSync(): void {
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
      console.log("sync-buildship-workflows background sync started");
      lastSyncResult = await syncBuildShipWorkflows(supabaseAdmin);
      console.log(
        "sync-buildship-workflows background sync completed",
        lastSyncResult,
      );
    } catch (error) {
      const message = errorMessage(error);
      lastSyncResult = { status: "error", error: message };
      console.error("sync-buildship-workflows background sync failed", error);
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

  console.log("sync-buildship-workflows function booted");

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
      console.error("sync-buildship-workflows request failed", error);
      return jsonResponse({ status: "error", error: message }, 500);
    }
  });
}
