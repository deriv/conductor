import "@supabase/functions-js/edge-runtime.d.ts";

import { parse as parseYaml } from "jsr:@std/yaml";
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

export type ServiceDependencySyncDefinition = {
  functionName: string;
  defaultConfig: SyncConfig;
  env: SyncEnvNames;
};

// One directed edge: client_name → depends_on_service
type ServiceDependencyEdgeRow = {
  client_name: string;
  calling_service: string;
  depends_on_service: string;
  allowed_scopes: string[];
  owners: string[];
  is_test_client: boolean;
  environment: string | null;
  source_sha: string;
  source_branch: string;
};

type SyncFailure = { client_name: string; error: string };
type IndexStatus = { sourceSha: string | null; rowCount: number };
type SupabaseAdminClient = SupabaseClient<any, "public", any>;

// Raw shape of a UserPoolClient entry in the parsed YAML
type UserPoolClientEntry = {
  Type: string;
  Owners?: string | string[];
  Environment?: string;
  DependsOn?: string | string[];
  Properties?: {
    AllowedOAuthScopes?: string[];
    [key: string]: unknown;
  };
};

// ---------------------------------------------------------------------------
// Constants
// ---------------------------------------------------------------------------

const MAX_FAILURES_IN_RESPONSE = 20;
const GITHUB_API_ORIGIN = "https://api.github.com";
const GITHUB_API_VERSION = "2022-11-28";
const GITHUB_USER_AGENT = "conductor-service-dependency-sync";
const USER_POOL_CLIENTS_PATH = "template/modules/user-pool-clients.yml";
const DEFAULT_CRON_SECRET_KEY_NAME = "cron";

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

function readConfig(
  definition: ServiceDependencySyncDefinition,
): SyncConfig {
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
    repo: optionalEnv(
      definition.env.githubRepo,
      definition.defaultConfig.repo,
    ),
    branch: optionalEnv(
      definition.env.githubBranch,
      definition.defaultConfig.branch,
    ),
    tableName: optionalEnv(
      definition.env.tableName,
      definition.defaultConfig.tableName,
    ),
    batchSize:
      Number.isFinite(batchSize) && batchSize > 0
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
  } catch (_e) {
    return String(error);
  }
}

// ---------------------------------------------------------------------------
// Edge extraction — parse user-pool-clients.yml into edge rows
// ---------------------------------------------------------------------------

/**
 * Derive the calling service name from a Cognito client name by stripping the
 * common "ServiceClient" or "Client" suffixes.
 *
 * Examples:
 *   "OrdersServiceClient"  → "Orders"
 *   "PlansClient"          → "Plans"
 */
function deriveCallingService(clientName: string): string {
  return clientName.replace(/ServiceClient$/, "").replace(/Client$/, "");
}

/**
 * Normalise DependsOn which can be a bare string or an array in the YAML.
 *
 * Deduplicates entries (preserving first-occurrence order) so that source YAML
 * with accidental duplicate service names — e.g. ExampleResourceService listed
 * twice — does not produce duplicate (client_name, depends_on_service) rows
 * that would cause a PostgreSQL 21000 ON CONFLICT cardinality error.
 */
function normaliseDependsOn(raw: string | string[] | undefined): string[] {
  if (!raw) return [];
  const items = typeof raw === "string"
    ? [raw]
    : raw.filter((s) => typeof s === "string" && s.trim() !== "");
  const seen = new Set<string>();
  return items.filter((s) => {
    if (seen.has(s)) return false;
    seen.add(s);
    return true;
  });
}

/**
 * Normalise Owners which can be a JSON-style string array or a real array.
 * The YAML source uses both forms, e.g.:
 *   Owners: ["a@x.com"]          → parsed as string by some YAML parsers
 *   Owners:\n  - "a@x.com"       → parsed as string[]
 */
function normaliseOwners(raw: string | string[] | undefined): string[] {
  if (!raw) return [];
  if (Array.isArray(raw)) return raw.filter((s) => typeof s === "string");
  // Handle the inline JSON array form: ["a@x.com", "b@x.com"]
  if (typeof raw === "string") {
    try {
      const parsed = JSON.parse(raw);
      if (Array.isArray(parsed)) return parsed;
    } catch (_e) {
      // Not JSON — treat as a single owner string
      return [raw];
    }
  }
  return [];
}

/**
 * Strip CloudFormation-specific YAML intrinsic function tags (e.g. !Ref, !Sub,
 * !If, !GetAtt) before handing the text to the standard YAML parser.
 *
 * The @std/yaml parser throws on unknown tags.  CloudFormation YAML uses these
 * as shorthand syntax on scalar and sequence values:
 *   UserPoolId: !Ref ExampleM2MAuthUserPool
 *   Value:      !Sub "${AWS::StackName}-resource"
 *
 * We do not consume any tagged values in our extraction (we only read Type,
 * Owners, DependsOn, Properties.AllowedOAuthScopes, and Environment), so
 * treating tagged scalars as plain strings is safe.
 *
 * The regex matches any `!Word` tag immediately followed by whitespace,
 * removing just the tag so the value is kept as a plain scalar.
 */
function stripCloudFormationTags(yamlText: string): string {
  return yamlText.replace(/!\w+(?=\s)/g, "");
}

/**
 * Parse the raw YAML text of user-pool-clients.yml into edge rows.
 * Each UserPoolClient entry produces one row per DependsOn service.
 */
function extractEdges(
  yamlText: string,
  sourceSha: string,
  sourceBranch: string,
  failures: SyncFailure[],
): ServiceDependencyEdgeRow[] {
  let parsed: Record<string, unknown>;
  try {
    parsed = parseYaml(stripCloudFormationTags(yamlText)) as Record<
      string,
      unknown
    >;
  } catch (err) {
    throw new Error(
      `Failed to parse ${USER_POOL_CLIENTS_PATH}: ${errorMessage(err)}`,
    );
  }

  // Keyed by "client_name|depends_on_service" — prevents duplicate rows that
  // would trigger a PostgreSQL 21000 cardinality error on upsert.
  const rowMap = new Map<string, ServiceDependencyEdgeRow>();

  for (const [clientName, rawEntry] of Object.entries(parsed)) {
    try {
      const entry = rawEntry as UserPoolClientEntry;

      // Only process Cognito user pool clients
      if (entry.Type !== "AWS::Cognito::UserPoolClient") continue;

      const dependsOn = normaliseDependsOn(entry.DependsOn);
      if (dependsOn.length === 0) continue;

      const owners = normaliseOwners(entry.Owners);
      const allScopes: string[] = entry.Properties?.AllowedOAuthScopes ?? [];
      const environment = entry.Environment ?? null;
      const isTestClient = environment === "staging";
      const callingService = deriveCallingService(clientName);

      for (const dep of dependsOn) {
        const rowKey = `${clientName}|${dep}`;
        if (rowMap.has(rowKey)) {
          logError(
            "service-dependency-sync",
            "Skipping duplicate (client_name, depends_on_service) edge",
            { client_name: clientName, depends_on_service: dep },
          );
          continue;
        }

        // Only include scopes that belong to this specific dependency
        const relevantScopes = allScopes.filter((scope) =>
          scope.startsWith(`${dep}/`)
        );

        rowMap.set(rowKey, {
          client_name: clientName,
          calling_service: callingService,
          depends_on_service: dep,
          allowed_scopes: relevantScopes,
          owners,
          is_test_client: isTestClient,
          environment,
          source_sha: sourceSha,
          source_branch: sourceBranch,
        });
      }
    } catch (err) {
      logError("service-dependency-sync", `Failed to process entry`, {
        client_name: clientName,
        error: errorMessage(err),
      });
      failures.push({ client_name: clientName, error: errorMessage(err) });
    }
  }

  return Array.from(rowMap.values());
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

  async getFileContent(config: SyncConfig, path: string): Promise<string> {
    const file = await this.fetchJson<{ content: string; encoding: string }>(
      `/repos/${config.owner}/${config.repo}/contents/${path}?ref=${
        encodeURIComponent(config.branch)
      }`,
    );

    if (file.encoding !== "base64") {
      throw new Error(
        `Unsupported GitHub file encoding for ${path}: ${file.encoding}`,
      );
    }

    return decodeBase64Utf8(file.content);
  }

  private async fetchJson<T>(path: string): Promise<T> {
    const url = `${GITHUB_API_ORIGIN}${path}`;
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
  for (let i = 0; i < binary.length; i++) {
    bytes[i] = binary.charCodeAt(i);
  }
  return new TextDecoder().decode(bytes);
}

// ---------------------------------------------------------------------------
// Supabase store
// ---------------------------------------------------------------------------

class ServiceDependencyStore {
  constructor(
    private readonly client: SupabaseAdminClient,
    private readonly tableName: string,
  ) {}

  async getIndexStatus(): Promise<IndexStatus> {
    const { count, data, error } = await this.client
      .from(this.tableName)
      .select("source_sha", { count: "exact" })
      .limit(1);

    if (error) {
      throw new Error(
        `Failed to read ${this.tableName}: ${errorMessage(error)}`,
      );
    }

    const rows = (data ?? []) as Array<{ source_sha?: string | null }>;
    return {
      sourceSha: rows[0]?.source_sha ?? null,
      rowCount: count ?? 0,
    };
  }

  async upsertRows(
    rows: ServiceDependencyEdgeRow[],
    batchSize: number,
  ): Promise<void> {
    for (let i = 0; i < rows.length; i += batchSize) {
      const batch = rows.slice(i, i + batchSize);
      const { error } = await this.client
        .from(this.tableName)
        .upsert(batch, { onConflict: "client_name,depends_on_service" });

      if (error) {
        throw new Error(
          `Failed to upsert ${batch.length} rows into ${this.tableName}: ${
            errorMessage(error)
          }`,
        );
      }
    }
  }

  async deleteStaleRows(
    currentEdgeKeys: Set<string>,
  ): Promise<number> {
    const { data, error } = await this.client
      .from(this.tableName)
      .select("client_name, depends_on_service");

    if (error) {
      throw new Error(
        `Failed to list existing rows in ${this.tableName}: ${
          errorMessage(error)
        }`,
      );
    }

    const existing = (data ?? []) as Array<{
      client_name: string;
      depends_on_service: string;
    }>;

    const staleRows = existing.filter(
      (row) =>
        !currentEdgeKeys.has(`${row.client_name}|${row.depends_on_service}`),
    );

    for (const row of staleRows) {
      const { error: delError } = await this.client
        .from(this.tableName)
        .delete()
        .eq("client_name", row.client_name)
        .eq("depends_on_service", row.depends_on_service);

      if (delError) {
        throw new Error(
          `Failed to delete stale row (${row.client_name}, ${row.depends_on_service}): ${
            errorMessage(delError)
          }`,
        );
      }
    }

    return staleRows.length;
  }
}

// ---------------------------------------------------------------------------
// Sync logic
// ---------------------------------------------------------------------------

async function syncServiceDependencyGraph(
  definition: ServiceDependencySyncDefinition,
  supabaseAdmin: SupabaseAdminClient,
): Promise<JsonObject> {
  const startedAt = Date.now();
  const config = readConfig(definition);
  const github = new GitHubClient(await resolveGitHubToken(config.owner));
  const store = new ServiceDependencyStore(supabaseAdmin, config.tableName);

  logInfo(definition.functionName, "sync config loaded", {
    owner: config.owner,
    repo: config.repo,
    branch: config.branch,
    table_name: config.tableName,
    batch_size: config.batchSize,
  });

  const latestSha = await github.getLatestCommitSha(config);
  logInfo(definition.functionName, "latest commit resolved", {
    branch: config.branch,
    source_sha: latestSha,
  });

  const existing = await store.getIndexStatus();
  logInfo(definition.functionName, "existing index status loaded", {
    existing_sha: existing.sourceSha,
    latest_sha: latestSha,
    existing_row_count: existing.rowCount,
  });

  const yamlText = await github.getFileContent(config, USER_POOL_CLIENTS_PATH);
  logInfo(definition.functionName, "user-pool-clients.yml fetched", {
    path: USER_POOL_CLIENTS_PATH,
    byte_length: yamlText.length,
  });

  const failures: SyncFailure[] = [];
  const rows = extractEdges(yamlText, latestSha, config.branch, failures);

  const needsSync =
    existing.sourceSha !== latestSha ||
    existing.rowCount !== rows.length;

  logInfo(definition.functionName, "edge extraction completed", {
    edge_count: rows.length,
    failure_count: failures.length,
    needs_sync: needsSync,
  });

  if (!needsSync) {
    logInfo(
      definition.functionName,
      "sync skipped because source SHA and row count are current",
      { source_sha: latestSha, row_count: existing.rowCount },
    );
    return {
      status: "skipped",
      reason: "source SHA and row count unchanged",
      source_branch: config.branch,
      source_sha: latestSha,
      row_count: existing.rowCount,
    };
  }

  await store.upsertRows(rows, config.batchSize);
  logInfo(definition.functionName, "rows upserted", {
    row_count: rows.length,
    table_name: config.tableName,
  });

  const currentEdgeKeys = new Set(
    rows.map((r) => `${r.client_name}|${r.depends_on_service}`),
  );
  const deletedStaleRows =
    failures.length === 0
      ? await store.deleteStaleRows(currentEdgeKeys)
      : 0;

  logInfo(definition.functionName, "stale rows cleanup completed", {
    deleted_stale_rows: deletedStaleRows,
    skipped_stale_delete: failures.length > 0,
  });

  return {
    status: failures.length === 0 ? "ok" : "partial_failure",
    source_branch: config.branch,
    source_sha: latestSha,
    edge_count: rows.length,
    failed_entries: failures.length,
    deleted_stale_rows: deletedStaleRows,
    skipped_stale_delete: failures.length > 0,
    failures: failures.slice(
      0,
      MAX_FAILURES_IN_RESPONSE,
    ) as unknown as JsonValue,
    duration_seconds: Math.round((Date.now() - startedAt) / 100) / 10,
  };
}

// ---------------------------------------------------------------------------
// HTTP server
// ---------------------------------------------------------------------------

export function serveServiceDependencySync(
  definition: ServiceDependencySyncDefinition,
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
      lastSyncResult = await syncServiceDependencyGraph(
        definition,
        supabaseAdmin,
      );
      console.log(
        `${definition.functionName} background sync completed`,
        lastSyncResult,
      );
    } catch (error) {
      const message = errorMessage(error);
      lastSyncResult = { status: "error", error: message };
      console.error(
        `${definition.functionName} background sync failed`,
        error,
      );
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
