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

type SyncConfig = {
  owner: string;
  repo: string;
  branch: string;
  sources: string[];
  tableName: string;
  stateTableName: string;
  batchSize: number;
};

export type CoreOpenApiSyncDefinition = {
  functionName: string;
  defaultConfig: Omit<SyncConfig, "sources"> & {
    sources?: string[];
  };
  env: {
    batchSize: string;
    githubOwner: string;
    githubRepo: string;
    githubBranch: string;
    filePaths?: string;
    tableName: string;
    stateTableName: string;
  };
};

type GitHubFileRef = {
  owner: string;
  repo: string;
  branch: string;
  filePath: string;
};

type OperationRow = {
  source_file: string;
  http_method: string;
  path: string;
  summary: string;
  description: string;
  operation_id: string;
  tags: string[];
  deprecated: boolean;
  operation: JsonObject;
  path_parameters: JsonValue[] | null;
  source_sha: string;
};

type ParsedSpec = {
  title: string;
  openapi: string;
  rows: OperationRow[];
};

type GitHubContentFile = {
  type?: string;
  encoding?: string;
  size?: number;
  sha?: string;
  content?: string;
};

type GitHubBlob = {
  encoding?: string;
  size?: number;
  content?: string;
};

type SupabaseAdminClient = SupabaseClient<any, "public", any>;

const GITHUB_API_ORIGIN = "https://api.github.com";
const GITHUB_API_VERSION = "2022-11-28";
const GITHUB_USER_AGENT = "conductor-core-openapi-sync";
const DEFAULT_CRON_SECRET_KEY_NAME = "cron";
const HTTP_METHODS = new Set([
  "get",
  "put",
  "post",
  "delete",
  "options",
  "head",
  "patch",
  "trace",
]);
const MAX_SPEC_BYTES = 4 * 1024 * 1024;
const TABLE_NAME_RE = /^[a-z][a-z0-9_]{0,62}$/;
const GITHUB_NAME_RE = /^[A-Za-z0-9._-]{1,100}$/;
const GITHUB_PATH_RE = /^(?!.*\.\.)[A-Za-z0-9._\-/]{1,256}$/;

function optionalEnv(name: string, fallback: string): string {
  return Deno.env.get(name) ?? fallback;
}

function cronSecretKeyName(): string {
  return optionalEnv("CRON_SECRET_KEY_NAME", DEFAULT_CRON_SECRET_KEY_NAME);
}

function jsonResponse(body: JsonObject, status = 200): Response {
  return new Response(JSON.stringify(body, null, 2), {
    status,
    headers: { "content-type": "application/json" },
  });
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

function requireIdentifier(value: string, label: string): string {
  if (!TABLE_NAME_RE.test(value)) {
    throw new Error(`Invalid ${label}: ${value}`);
  }
  return value;
}

function requireGitHubName(value: string, label: string): string {
  if (!GITHUB_NAME_RE.test(value) || value.includes("..")) {
    throw new Error(`Invalid ${label}: ${value}`);
  }
  return value;
}

function decodeGitHubPath(path: string): string {
  let current = path;
  for (let i = 0; i < 3; i++) {
    const next = decodeURIComponent(current);
    if (next === current) return current;
    current = next;
  }
  return current;
}

function requireGitHubPath(value: string): string {
  const trimmed = value.replace(/^\/+/, "");
  let decoded: string;
  try {
    decoded = decodeGitHubPath(trimmed);
  } catch {
    throw new Error(`Invalid GitHub file path: ${value}`);
  }
  if (
    trimmed.split("/").includes("..") ||
    decoded.split("/").includes("..") ||
    !GITHUB_PATH_RE.test(trimmed)
  ) {
    throw new Error(`Invalid GitHub file path: ${value}`);
  }
  return trimmed;
}

const DEFAULT_OPENAPI_SOURCES = [
  "openapi/openapi.json",
  "openapi/identity_openapi.json",
  "openapi/pii_openapi.json",
];

function readSources(definition: CoreOpenApiSyncDefinition): string[] {
  const pathsRaw = definition.env.filePaths
    ? optionalEnv(definition.env.filePaths, "")
    : "";
  if (pathsRaw.trim()) {
    return pathsRaw.split(",").map((path) => requireGitHubPath(path.trim()));
  }
  const defaults = definition.defaultConfig.sources?.length
    ? definition.defaultConfig.sources
    : DEFAULT_OPENAPI_SOURCES;
  return defaults.map((path) => requireGitHubPath(path));
}

function readConfig(definition: CoreOpenApiSyncDefinition): SyncConfig {
  const batchSize = Number(
    optionalEnv(
      definition.env.batchSize,
      String(definition.defaultConfig.batchSize),
    ),
  );
  return {
    owner: requireGitHubName(
      optionalEnv(
        definition.env.githubOwner,
        definition.defaultConfig.owner,
      ),
      "GitHub owner",
    ),
    repo: requireGitHubName(
      optionalEnv(definition.env.githubRepo, definition.defaultConfig.repo),
      "GitHub repo",
    ),
    branch: requireGitHubName(
      optionalEnv(
        definition.env.githubBranch,
        definition.defaultConfig.branch,
      ),
      "GitHub branch",
    ),
    sources: readSources(definition),
    tableName: requireIdentifier(
      optionalEnv(
        definition.env.tableName,
        definition.defaultConfig.tableName,
      ),
      "table name",
    ),
    stateTableName: requireIdentifier(
      optionalEnv(
        definition.env.stateTableName,
        definition.defaultConfig.stateTableName,
      ),
      "state table name",
    ),
    batchSize:
      Number.isFinite(batchSize) && batchSize > 0
        ? Math.min(batchSize, 100)
        : definition.defaultConfig.batchSize,
  };
}

function sourceUrl(ref: GitHubFileRef): string {
  return (
    `https://raw.githubusercontent.com/${ref.owner}/${ref.repo}/` +
    `${ref.branch}/${ref.filePath}`
  );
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

function asObject(value: unknown): Record<string, unknown> | null {
  return value !== null && typeof value === "object" && !Array.isArray(value)
    ? value as Record<string, unknown>
    : null;
}

export function parseCoreOpenApiOperations(
  spec: unknown,
  sourceSha: string,
  sourceFile = "openapi/openapi.json",
): ParsedSpec {
  const root = asObject(spec);
  if (root === null) {
    throw new Error("Core OpenAPI document must be a JSON object");
  }
  const info = asObject(root.info) ?? {};
  const title = typeof info.title === "string" ? info.title : "";
  const openapi = typeof root.openapi === "string" ? root.openapi : "";
  const paths = asObject(root.paths);
  if (paths === null) {
    throw new Error("Core OpenAPI document has no paths");
  }

  const rows: OperationRow[] = [];
  for (const [path, rawItem] of Object.entries(paths)) {
    if (typeof path !== "string" || path.length === 0 || path.length > 512) {
      continue;
    }
    const item = asObject(rawItem);
    if (item === null) continue;
    const rawParams = item.parameters;
    const pathParameters = Array.isArray(rawParams) ? rawParams as JsonValue[] : null;
    for (const [method, rawOperation] of Object.entries(item)) {
      if (!HTTP_METHODS.has(method.toLowerCase())) continue;
      const operation = asObject(rawOperation);
      if (operation === null) continue;
      const rawTags = operation.tags;
      const tags = Array.isArray(rawTags)
        ? rawTags.filter((tag): tag is string => typeof tag === "string")
        : [];
      rows.push({
        source_file: sourceFile,
        http_method: method.toUpperCase(),
        path,
        summary: typeof operation.summary === "string" ? operation.summary : "",
        description: typeof operation.description === "string"
          ? operation.description
          : "",
        operation_id: typeof operation.operationId === "string"
          ? operation.operationId
          : "",
        tags,
        deprecated: Boolean(operation.deprecated),
        // Full OpenAPI operation object: parameters, requestBody, responses,
        // examples, security, tags, description. Catalog columns are a
        // searchable projection of the same object.
        operation: operation as JsonObject,
        path_parameters: pathParameters,
        source_sha: sourceSha,
      });
    }
  }
  if (rows.length === 0) {
    throw new Error("Core OpenAPI document contains no HTTP operations");
  }
  return { title, openapi, rows };
}

class GitHubClient {
  constructor(private readonly token: string) {}

  async fetchFile(config: GitHubFileRef): Promise<{ sha: string; text: string }> {
    const encodedPath = config.filePath
      .split("/")
      .map((segment) => encodeURIComponent(segment))
      .join("/");
    const meta = await this.fetchJson<GitHubContentFile>(
      `/repos/${config.owner}/${config.repo}/contents/${encodedPath}?ref=${
        encodeURIComponent(config.branch)
      }`,
    );
    if (meta.type && meta.type !== "file") {
      throw new Error(`GitHub path is not a file: ${config.filePath}`);
    }
    const sha = typeof meta.sha === "string" ? meta.sha : "";
    if (!sha) {
      throw new Error(`GitHub contents response missing sha for ${config.filePath}`);
    }
    const size = typeof meta.size === "number" ? meta.size : 0;
    if (size > MAX_SPEC_BYTES) {
      throw new Error(
        `Core OpenAPI file exceeds the ${MAX_SPEC_BYTES}-byte limit (${size})`,
      );
    }

    // Files >1MB come back as encoding: none with an empty content envelope.
    if (meta.encoding === "base64" && typeof meta.content === "string" && meta.content) {
      const text = decodeBase64Utf8(meta.content);
      if (text.length > MAX_SPEC_BYTES) {
        throw new Error(
          `Core OpenAPI file exceeds the ${MAX_SPEC_BYTES}-byte limit`,
        );
      }
      return { sha, text };
    }

    const blob = await this.fetchJson<GitHubBlob>(
      `/repos/${config.owner}/${config.repo}/git/blobs/${encodeURIComponent(sha)}`,
    );
    if (blob.encoding !== "base64" || typeof blob.content !== "string") {
      throw new Error(
        `Unsupported GitHub blob encoding for ${config.filePath}: ${blob.encoding}`,
      );
    }
    const blobSize = typeof blob.size === "number" ? blob.size : 0;
    if (blobSize > MAX_SPEC_BYTES) {
      throw new Error(
        `Core OpenAPI blob exceeds the ${MAX_SPEC_BYTES}-byte limit (${blobSize})`,
      );
    }
    const text = decodeBase64Utf8(blob.content);
    if (text.length > MAX_SPEC_BYTES) {
      throw new Error(
        `Core OpenAPI file exceeds the ${MAX_SPEC_BYTES}-byte limit`,
      );
    }
    return { sha, text };
  }

  private async fetchJson<T>(path: string): Promise<T> {
    const url = `${GITHUB_API_ORIGIN}${path}`;
    const response = await fetch(url, {
      redirect: "error",
      headers: {
        accept: "application/vnd.github+json",
        authorization: `Bearer ${this.token}`,
        "x-github-api-version": GITHUB_API_VERSION,
        "user-agent": GITHUB_USER_AGENT,
      },
    });
    if (!response.ok) {
      const text = (await response.text()).slice(0, 200);
      throw new Error(
        `GitHub request failed ${response.status} ${response.statusText}: ${text}`,
      );
    }
    return await response.json() as T;
  }
}

export function staleOpenApiRows<
  T extends { source_file: string; source_sha: string },
>(existing: T[], sourceFile: string, sourceSha: string): T[] {
  return existing.filter(
    (row) => row.source_file === sourceFile && row.source_sha !== sourceSha,
  );
}

class CoreOpenApiStore {
  constructor(
    private readonly client: SupabaseAdminClient,
    private readonly tableName: string,
    private readonly stateTableName: string,
  ) {}

  async getIndexedSha(sourceFile: string): Promise<string | null> {
    const { data, error } = await this.client
      .from(this.stateTableName)
      .select("source_sha")
      .eq("id", sourceFile)
      .limit(1);
    if (error) {
      throw new Error(
        `Failed to read ${this.stateTableName}: ${errorMessage(error)}`,
      );
    }
    const rows = (data ?? []) as Array<{ source_sha?: string | null }>;
    return rows[0]?.source_sha ?? null;
  }

  async upsertRows(rows: OperationRow[], batchSize: number): Promise<void> {
    for (let i = 0; i < rows.length; i += batchSize) {
      const batch = rows.slice(i, i + batchSize);
      const { error } = await this.client
        .from(this.tableName)
        .upsert(batch, { onConflict: "source_file,http_method,path" });
      if (error) {
        throw new Error(
          `Failed to upsert ${batch.length} rows into ${this.tableName}: ${
            errorMessage(error)
          }`,
        );
      }
    }
  }

  async deleteStale(sourceFile: string, sourceSha: string): Promise<number> {
    const { error, count } = await this.client
      .from(this.tableName)
      .delete({ count: "exact" })
      .eq("source_file", sourceFile)
      .neq("source_sha", sourceSha);
    if (error) {
      throw new Error(
        `Failed to delete stale rows from ${this.tableName}: ${
          errorMessage(error)
        }`,
      );
    }
    return count ?? 0;
  }

  async upsertState(
    ref: GitHubFileRef,
    parsed: ParsedSpec,
    sourceSha: string,
  ): Promise<void> {
    const { error } = await this.client.from(this.stateTableName).upsert(
      {
        id: ref.filePath,
        source_url: sourceUrl(ref),
        title: parsed.title,
        openapi: parsed.openapi,
        source_sha: sourceSha,
        operation_count: parsed.rows.length,
        ingested_at: new Date().toISOString(),
      },
      { onConflict: "id" },
    );
    if (error) {
      throw new Error(
        `Failed to upsert ${this.stateTableName}: ${errorMessage(error)}`,
      );
    }
  }
}

async function syncOneSource(
  definition: CoreOpenApiSyncDefinition,
  config: SyncConfig,
  github: GitHubClient,
  store: CoreOpenApiStore,
  filePath: string,
): Promise<JsonObject> {
  const ref: GitHubFileRef = {
    owner: config.owner,
    repo: config.repo,
    branch: config.branch,
    filePath,
  };
  const file = await github.fetchFile(ref);
  const existingSha = await store.getIndexedSha(filePath);
  if (existingSha === file.sha) {
    console.log(`[${definition.functionName}] already up to date`, {
      source_file: filePath,
      source_sha: file.sha,
    });
    return {
      status: "skipped",
      reason: "source_sha_unchanged",
      source_file: filePath,
      source_sha: file.sha,
    };
  }

  let parsedJson: unknown;
  try {
    parsedJson = JSON.parse(file.text);
  } catch (error) {
    throw new Error(
      `OpenAPI document ${filePath} is not valid JSON: ${errorMessage(error)}`,
    );
  }
  const parsed = parseCoreOpenApiOperations(parsedJson, file.sha, filePath);
  await store.upsertRows(parsed.rows, config.batchSize);
  const deleted = await store.deleteStale(filePath, file.sha);
  await store.upsertState(ref, parsed, file.sha);
  return {
    status: "synced",
    source_file: filePath,
    source_sha: file.sha,
    operation_count: parsed.rows.length,
    stale_deleted: deleted,
  };
}

type SyncFailure = { path: string; error: string };

const MAX_FAILURES_IN_RESPONSE = 20;

/** Run each source independently so one failure does not abort the rest. */
export async function collectSourceSyncResults(
  filePaths: string[],
  syncOne: (filePath: string) => Promise<JsonObject>,
  onError?: (filePath: string, error: string) => void,
): Promise<{ sources: JsonValue[]; failures: SyncFailure[] }> {
  const sources: JsonValue[] = [];
  const failures: SyncFailure[] = [];

  for (const filePath of filePaths) {
    try {
      sources.push(await syncOne(filePath));
    } catch (error) {
      const message = errorMessage(error);
      onError?.(filePath, message);
      failures.push({ path: filePath, error: message });
      sources.push({
        status: "error",
        source_file: filePath,
        error: message,
      });
    }
  }

  return { sources, failures };
}

export function aggregateCoreOpenApiResult(
  sources: JsonValue[],
  failures: SyncFailure[],
  durationMs: number,
): JsonObject {
  const status = failures.length > 0
    ? "partial_failure"
    : sources.every((row) => asObject(row)?.status === "skipped")
    ? "skipped"
    : "synced";

  return {
    status,
    sources,
    failed_sources: failures.length,
    failures: failures.slice(
      0,
      MAX_FAILURES_IN_RESPONSE,
    ) as unknown as JsonValue,
    duration_ms: durationMs,
  };
}

async function syncCoreOpenApi(
  definition: CoreOpenApiSyncDefinition,
  supabaseAdmin: SupabaseAdminClient,
): Promise<JsonObject> {
  const startedAt = Date.now();
  const config = readConfig(definition);
  const github = new GitHubClient(await resolveGitHubToken(config.owner));
  const store = new CoreOpenApiStore(
    supabaseAdmin,
    config.tableName,
    config.stateTableName,
  );

  console.log(`[${definition.functionName}] sync config loaded`, {
    owner: config.owner,
    repo: config.repo,
    branch: config.branch,
    sources: config.sources,
    table_name: config.tableName,
  });

  const { sources, failures } = await collectSourceSyncResults(
    config.sources,
    (filePath) =>
      syncOneSource(definition, config, github, store, filePath),
    (filePath, error) => {
      console.error(`[${definition.functionName}] source sync failed`, {
        source_file: filePath,
        error,
      });
    },
  );

  const result = aggregateCoreOpenApiResult(
    sources,
    failures,
    Date.now() - startedAt,
  );
  console.log(`[${definition.functionName}] sync completed`, result);
  return result;
}

export function serveCoreOpenApiSync(
  definition: CoreOpenApiSyncDefinition,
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
      lastSyncResult = await syncCoreOpenApi(definition, supabaseAdmin);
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
      status: syncInProgress ? "running" : "idle",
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

if (import.meta.main) {
  const loginOp = {
    summary: "Login",
    tags: ["login"],
    responses: { "200": { description: "" } },
  };
  const core = parseCoreOpenApiOperations(
    {
      openapi: "3.1.0",
      info: { title: "Your Org API" },
      paths: {
        "/login": { post: loginOp },
        "/accounts/transfer": {
          post: {
            summary: "Transfer between accounts",
            tags: ["Accounts"],
            requestBody: {
              content: {
                "application/json": {
                  schema: {
                    type: "object",
                    properties: { amount: { type: "string" } },
                    required: ["amount"],
                  },
                },
              },
            },
            responses: { "200": { description: "" } },
          },
        },
      },
    },
    "sha-core",
    "openapi/openapi.json",
  );
  const identity = parseCoreOpenApiOperations(
    {
      openapi: "3.0.1",
      info: { title: "Your Org Identity" },
      paths: { "/login": { post: loginOp } },
    },
    "sha-identity",
    "openapi/identity_openapi.json",
  );
  const coreLogin = core.rows.find(
    (row) => row.http_method === "POST" && row.path === "/login",
  );
  const identityLogin = identity.rows.find(
    (row) => row.http_method === "POST" && row.path === "/login",
  );
  if (
    core.rows.length !== 2 ||
    identity.rows.length !== 1 ||
    coreLogin?.source_file !== "openapi/openapi.json" ||
    identityLogin?.source_file !== "openapi/identity_openapi.json" ||
    coreLogin?.source_sha === identityLogin?.source_sha
  ) {
    throw new Error("parseCoreOpenApiOperations self-check failed");
  }
  const stale = staleOpenApiRows(
    [
      {
        source_file: "openapi/openapi.json",
        source_sha: "sha-old",
        path: "/login",
      },
      {
        source_file: "openapi/identity_openapi.json",
        source_sha: "sha-identity",
        path: "/login",
      },
    ],
    "openapi/openapi.json",
    "sha-core",
  );
  if (
    stale.length !== 1 ||
    stale[0]?.source_file !== "openapi/openapi.json"
  ) {
    throw new Error("staleOpenApiRows self-check failed");
  }
  if (requireGitHubPath("openapi/openapi.json") !== "openapi/openapi.json") {
    throw new Error("requireGitHubPath self-check failed");
  }
  for (const bad of [
    "../secret.json",
    "foo/../bar.json",
    "%2E%2E/secret.json",
    "foo/%2e%2e/bar.json",
    "..%2Fsecret.json",
  ]) {
    let rejected = false;
    try {
      requireGitHubPath(bad);
    } catch {
      rejected = true;
    }
    if (!rejected) {
      throw new Error(`requireGitHubPath should reject traversal: ${bad}`);
    }
  }

  // One source failure must not abort siblings.
  const isolation = await collectSourceSyncResults(
    ["ok.json", "bad.json", "also-ok.json"],
    async (filePath) => {
      if (filePath === "bad.json") throw new Error("source boom");
      return { status: "synced", source_file: filePath };
    },
  );
  const summarized = aggregateCoreOpenApiResult(
    isolation.sources,
    isolation.failures,
    0,
  );
  if (
    summarized.status !== "partial_failure" ||
    isolation.failures.length !== 1 ||
    isolation.failures[0]?.path !== "bad.json" ||
    isolation.sources.length !== 3
  ) {
    throw new Error("collectSourceSyncResults self-check failed");
  }

  console.log("core-openapi-sync self-check ok");
}
