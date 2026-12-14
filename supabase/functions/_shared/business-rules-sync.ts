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

export type SyncConfig = {
  owner: string;
  repo: string;
  branch: string;
  rulesDirPath: string;
  scope: string;
  projectId: string;
  tableName: string;
  batchSize: number;
};

export type SyncEnvNames = {
  batchSize: string;
  tableName: string;
};

/**
 * Generic GoRules business-rules sync. Source repositories come from the JSON
 * array env var named by `sourcesEnv`, e.g.
 *
 *   [{"repo": "your-org/your-business-rules-repo", "branch": "main",
 *     "rulesDirPath": "rules", "scope": "example", "projectId": "..."}]
 *
 * Per-entry keys: `repo` ("owner/name", required), `owner` (when `repo` has no
 * slash), `branch` (omit to use the GitHub default_branch), `rulesDirPath`
 * (default `rules`), `scope` (storage scope, default = repo name; must be
 * unique across sources), `projectId` (GoRules project id, optional).
 */
export type BusinessRulesSyncDefinition = {
  functionName: string;
  sourcesEnv: string;
  defaults: { rulesDirPath: string; tableName: string; batchSize: number };
  env: SyncEnvNames;
};

type RuleFileRow = {
  scope: string;
  file_name: string;
  project_id: string;
  source_repo: string;
  source_branch: string;
  source_sha: string;
  optimized_content: string;
  nodes: Array<{ name: string; type: string }>;
};

type SyncFailure = { path: string; error: string };
type SupabaseAdminClient = SupabaseClient<any, "public", any>;

const MAX_FAILURES_IN_RESPONSE = 20;
const GITHUB_API_ORIGIN = "https://api.github.com";
const GITHUB_API_VERSION = "2022-11-28";
const GITHUB_USER_AGENT = "conductor-business-rules-sync";

// Name of the secret key in Project Settings -> API Keys that callers must present.
// Override locally with CRON_SECRET_KEY_NAME=default if your local Supabase
// runtime exposes the secret key under the default key name.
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

function readConfigs(definition: BusinessRulesSyncDefinition): SyncConfig[] {
  const batchSize = positiveIntEnv(
    definition.env.batchSize,
    definition.defaults.batchSize,
  );
  const tableName = optionalEnv(
    definition.env.tableName,
    definition.defaults.tableName,
  );

  const configs = readSyncSources(definition.sourcesEnv).map(
    (entry, index) => {
      const { owner, repo } = resolveOwnerRepo(
        entry,
        definition.sourcesEnv,
        index,
      );
      return {
        owner,
        repo,
        branch: sourceString(entry, "branch"),
        rulesDirPath: sourceString(
          entry,
          "rulesDirPath",
          definition.defaults.rulesDirPath,
        ).replace(/\/+$/, ""),
        scope: sourceString(entry, "scope", repo),
        projectId: sourceString(entry, "projectId"),
        tableName,
        batchSize,
      };
    },
  );

  const seenScopes = new Set<string>();
  for (const config of configs) {
    if (seenScopes.has(config.scope)) {
      throw new Error(
        `${definition.sourcesEnv} has duplicate scope ${config.scope}; ` +
          "each business-rules source needs a unique scope",
      );
    }
    seenScopes.add(config.scope);
  }

  return configs;
}

function jsonResponse(body: JsonObject, status = 200): Response {
  return new Response(JSON.stringify(body, null, 2), {
    status,
    headers: { "content-type": "application/json" },
  });
}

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

  async getDefaultBranch(
    config: Pick<SyncConfig, "owner" | "repo">,
  ): Promise<string> {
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

  async getRulesTree(
    config: SyncConfig,
    commitSha: string,
  ): Promise<GitHubTreeItem[]> {
    const tree = await this.fetchJson<GitHubTreeResponse>(
      `/repos/${config.owner}/${config.repo}/git/trees/${commitSha}?recursive=1`,
    );

    if (tree.truncated) {
      throw new Error(
        "GitHub tree response was truncated; cannot safely sync all rules files",
      );
    }

    const rulesPrefix = `${config.rulesDirPath}/`;
    return tree.tree.filter((item) =>
      item.type === "blob" && item.path.startsWith(rulesPrefix)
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

export function optimizeGorulesData(data: JsonValue): string {
  const { nodes, edges, unsupportedType } = extractGraph(data);
  if (unsupportedType) return `Unsupported data type: ${unsupportedType}`;

  return [renderEdges(edges, nodes), ...nodes.map(renderNode)]
    .filter((section) => section.length > 0)
    .join("\n");
}

function extractGraph(data: JsonValue): {
  nodes: JsonObject[];
  edges: JsonObject[];
  unsupportedType?: string;
} {
  if (Array.isArray(data)) {
    return { nodes: data.filter(isRecord), edges: [] };
  }

  if (isRecord(data)) {
    return {
      nodes: asRecordArray(data.nodes),
      edges: asRecordArray(data.edges),
    };
  }

  return { nodes: [], edges: [], unsupportedType: typeof data };
}

function renderEdges(edges: JsonObject[], nodes: JsonObject[]): string {
  if (edges.length === 0) return "";

  const nodeNamesById = new Map<string, string>();
  for (const node of nodes) {
    nodeNamesById.set(
      stringValue(node.id),
      stringValue(node.name, stringValue(node.label)),
    );
  }

  const lines = ["=== EDGES (Logic Flow) ==="];
  for (const edge of edges) {
    const sourceId = stringValue(edge.sourceId, "unknown");
    const targetId = stringValue(edge.targetId, "unknown");
    const source = nodeNamesById.get(sourceId) ?? sourceId;
    const target = nodeNamesById.get(targetId) ?? targetId;
    lines.push(`${source} -> ${target}`);
  }

  lines.push("\n");
  return lines.join("\n");
}

function renderNode(node: JsonObject): string {
  const name = stringValue(node.name, stringValue(node.label, "Unnamed"));
  const nodeType = stringValue(node.type, "unknown");
  const content = getNodeContent(node, nodeType);
  const lines = [`=== NODE: ${name} (${nodeType}) ===`];

  if (nodeType === "decisionTableNode") {
    lines.push(renderDecisionTableNode(content));
  } else if (nodeType === "functionNode") {
    lines.push("--- Code ---", stringValue(content.source), "\n");
  } else {
    lines.push(JSON.stringify(content, null, 2), "\n");
  }

  return lines.join("\n");
}

function getNodeContent(node: JsonObject, nodeType: string): JsonObject {
  const content = isRecord(node.content) ? node.content : {};
  if (Object.keys(content).length > 0 || nodeType === "decisionTableNode") {
    return content;
  }

  const relevantFields: JsonObject = {};
  for (
    const key of [
      "description",
      "inputs",
      "output",
      "label",
      "workflowId",
      "condition",
    ]
  ) {
    if (key in node) relevantFields[key] = node[key];
  }

  return relevantFields;
}

function renderDecisionTableNode(content: JsonObject): string {
  const inputs = asRecordArray(content.inputs);
  const outputs = asRecordArray(content.outputs);
  const lines = [
    `Inputs: ${inputs.map((input) => stringValue(input.name)).join(", ")}`,
    `Outputs: ${outputs.map((output) => stringValue(output.name)).join(", ")}`,
  ];

  const rules = asRecordArray(content.rules);
  if (rules.length === 0) return lines.join("\n");

  const columnIdToName = buildColumnNameMap(inputs, outputs);
  const keys = Object.keys(rules[0]).filter((key) => !key.startsWith("_"));
  const headers = keys.map((key) => columnIdToName.get(key) ?? key);

  lines.push("\n--- Rules Table (CSV Representation) ---");
  lines.push(toCsv(rules, headers, keys));
  return lines.join("\n");
}

function buildColumnNameMap(
  inputs: JsonObject[],
  outputs: JsonObject[],
): Map<string, string> {
  const columnIdToName = new Map<string, string>();

  for (const input of inputs) {
    columnIdToName.set(stringValue(input.id), stringValue(input.name, "Input"));
  }

  for (const output of outputs) {
    columnIdToName.set(stringValue(output.id), stringValue(output.name));
  }

  return columnIdToName;
}

export function extractNodesSummary(
  optimizedContent: string,
): Array<{ name: string; type: string }> {
  const nodes: Array<{ name: string; type: string }> = [];
  const pattern = /=== NODE: ([^(]+) \(([^)]+)\) ===/g;

  for (const match of optimizedContent.matchAll(pattern)) {
    nodes.push({ name: match[1].trim(), type: match[2].trim() });
  }

  return nodes;
}

function isRecord(value: JsonValue | unknown): value is JsonObject {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function asArray(value: JsonValue | undefined): JsonValue[] {
  return Array.isArray(value) ? value : [];
}

function asRecordArray(value: JsonValue | undefined): JsonObject[] {
  return asArray(value).filter(isRecord);
}

function stringValue(value: JsonValue | undefined, fallback = ""): string {
  return typeof value === "string" ? value : fallback;
}

function csvEscape(value: JsonValue | undefined): string {
  if (value === null || value === undefined) return "";

  const text = typeof value === "boolean"
    ? value ? "True" : "False"
    : typeof value === "string"
    ? value
    : JSON.stringify(value);
  if (/[",\n\r]/.test(text)) return `"${text.replace(/"/g, '""')}"`;

  return text;
}

function toCsv(rows: JsonObject[], headers: string[], keys: string[]): string {
  const lines = [headers.map((header) => csvEscape(header)).join(",")];

  for (const row of rows) {
    lines.push(keys.map((key) => csvEscape(row[key])).join(","));
  }

  return `${lines.join("\r\n")}\r\n`;
}

class BusinessRulesStore {
  constructor(
    private readonly client: SupabaseAdminClient,
    private readonly tableName: string,
  ) {}

  async getExistingSourceSha(scope: string): Promise<string | null> {
    const { data, error } = await this.client
      .from(this.tableName)
      .select("source_sha")
      .eq("scope", scope)
      .limit(1);

    if (error) throw error;

    const rows = (data ?? []) as Array<{ source_sha?: string | null }>;
    return rows[0]?.source_sha ?? null;
  }

  async upsertRows(rows: RuleFileRow[], batchSize: number): Promise<void> {
    for (let index = 0; index < rows.length; index += batchSize) {
      const batch = rows.slice(index, index + batchSize);
      const { error } = await this.client
        .from(this.tableName)
        .upsert(batch, { onConflict: "scope,file_name" });

      if (error) throw error;
    }
  }

  async deleteStaleRows(
    scope: string,
    currentFileNames: Set<string>,
  ): Promise<number> {
    const { data, error } = await this.client
      .from(this.tableName)
      .select("file_name")
      .eq("scope", scope);

    if (error) throw error;

    const rows = (data ?? []) as Array<{ file_name: string }>;
    const staleFileNames = rows
      .map((row) => row.file_name)
      .filter((fileName) => !currentFileNames.has(fileName));

    await this.deleteFiles(scope, staleFileNames);
    return staleFileNames.length;
  }

  private async deleteFiles(scope: string, fileNames: string[]): Promise<void> {
    for (const fileName of fileNames) {
      const { error } = await this.client
        .from(this.tableName)
        .delete()
        .eq("scope", scope)
        .eq("file_name", fileName);

      if (error) throw error;
    }
  }
}

async function syncBusinessRules(
  definition: BusinessRulesSyncDefinition,
  supabaseAdmin: SupabaseAdminClient,
  requestedSource: string | null,
): Promise<JsonObject> {
  const startedAt = Date.now();
  const configs = selectSources(
    readConfigs(definition),
    requestedSource,
    (config) => [config.scope, `${config.owner}/${config.repo}`, config.repo],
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
    (config) => `${config.scope} (${config.owner}/${config.repo})`,
    (config) => syncBusinessRulesSource(config, supabaseAdmin),
    (source, error) =>
      console.error(`${definition.functionName} source sync failed`, {
        source,
        error: error instanceof Error ? error.message : String(error),
      }),
  );

  return {
    status,
    source_count: sources.length,
    sources: sources as unknown as JsonValue,
    duration_seconds: Math.round((Date.now() - startedAt) / 100) / 10,
  };
}

async function syncBusinessRulesSource(
  config: SyncConfig,
  supabaseAdmin: SupabaseAdminClient,
): Promise<JsonObject> {
  const startedAt = Date.now();
  const sourceRepo = `${config.owner}/${config.repo}`;
  const github = new GitHubClient(await resolveGitHubToken(config.owner));
  if (!config.branch) {
    config.branch = await github.getDefaultBranch(config);
  }
  const store = new BusinessRulesStore(supabaseAdmin, config.tableName);

  const latestSha = await github.getLatestCommitSha(config);
  const existingSha = await store.getExistingSourceSha(config.scope);

  if (existingSha === latestSha) {
    return skippedResult(config, sourceRepo, latestSha);
  }

  const treeItems = await github.getRulesTree(config, latestSha);
  const { rows, failures } = await buildRuleRows({
    config,
    github,
    sourceRepo,
    latestSha,
    treeItems,
  });

  await store.upsertRows(rows, config.batchSize);
  const deletedStaleRows = failures.length === 0
    ? await store.deleteStaleRows(
      config.scope,
      new Set(rows.map((row) => row.file_name)),
    )
    : 0;

  return syncResult({
    config,
    sourceRepo,
    latestSha,
    scannedFiles: treeItems.length,
    successfulFiles: rows.length,
    deletedStaleRows,
    failures,
    skippedStaleDelete: failures.length > 0,
    startedAt,
  });
}

async function buildRuleRows(params: {
  config: SyncConfig;
  github: GitHubClient;
  sourceRepo: string;
  latestSha: string;
  treeItems: GitHubTreeItem[];
}): Promise<{ rows: RuleFileRow[]; failures: SyncFailure[] }> {
  const rows: RuleFileRow[] = [];
  const failures: SyncFailure[] = [];

  for (const item of params.treeItems) {
    try {
      rows.push(await buildRuleRow(params, item));
    } catch (error) {
      failures.push({
        path: item.path,
        error: error instanceof Error ? error.message : String(error),
      });
    }
  }

  return { rows, failures };
}

async function buildRuleRow(
  params: {
    config: SyncConfig;
    github: GitHubClient;
    sourceRepo: string;
    latestSha: string;
  },
  item: GitHubTreeItem,
): Promise<RuleFileRow> {
  const rawText = await params.github.getBlobText(item.url);
  const json = JSON.parse(rawText) as JsonValue;
  const optimizedContent = optimizeGorulesData(json);

  return {
    scope: params.config.scope,
    file_name: item.path,
    project_id: params.config.projectId,
    source_repo: params.sourceRepo,
    source_branch: params.config.branch,
    source_sha: params.latestSha,
    optimized_content: optimizedContent,
    nodes: extractNodesSummary(optimizedContent),
  };
}

function skippedResult(
  config: SyncConfig,
  sourceRepo: string,
  latestSha: string,
): JsonObject {
  return {
    status: "skipped",
    reason: "source SHA unchanged",
    scope: config.scope,
    source_repo: sourceRepo,
    source_branch: config.branch,
    source_sha: latestSha,
  };
}

function syncResult(params: {
  config: SyncConfig;
  sourceRepo: string;
  latestSha: string;
  scannedFiles: number;
  successfulFiles: number;
  deletedStaleRows: number;
  failures: SyncFailure[];
  skippedStaleDelete: boolean;
  startedAt: number;
}): JsonObject {
  return {
    status: params.failures.length === 0 ? "ok" : "partial_failure",
    scope: params.config.scope,
    source_repo: params.sourceRepo,
    source_branch: params.config.branch,
    source_sha: params.latestSha,
    scanned_files: params.scannedFiles,
    successful_files: params.successfulFiles,
    failed_files: params.failures.length,
    deleted_stale_rows: params.deletedStaleRows,
    skipped_stale_delete: params.skippedStaleDelete,
    failures: params.failures.slice(
      0,
      MAX_FAILURES_IN_RESPONSE,
    ) as unknown as JsonValue,
    duration_seconds: Math.round((Date.now() - params.startedAt) / 100) / 10,
  };
}

export function serveBusinessRulesSync(
  definition: BusinessRulesSyncDefinition,
): void {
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
      lastSyncResult = await syncBusinessRules(
        definition,
        supabaseAdmin,
        requestedSource,
      );
      console.log(
        `${definition.functionName} background sync completed`,
        lastSyncResult,
      );
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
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

      if (req.method === "GET") {
        return jsonResponse(statusResponse());
      }

      if (req.method !== "POST") {
        return jsonResponse({ error: "Method not allowed" }, 405);
      }

      const requestedSource = await readRequestedSource(bodyRequest);
      return jsonResponse(
        enqueueBackgroundSync(ctx.supabaseAdmin, requestedSource),
        202,
      );
    } catch (error) {
      if (error instanceof Response) return error;

      const message = error instanceof Error ? error.message : String(error);
      console.error(`${definition.functionName} request failed`, error);
      return jsonResponse({ status: "error", error: message }, 500);
    }
  });
}
