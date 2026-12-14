import "@supabase/functions-js/edge-runtime.d.ts";

import { createClient, type SupabaseClient } from "@supabase/supabase-js";

import {
  isAppConfigured,
  mintInstallationToken,
} from "../_shared/github-app-auth.ts";

type JsonValue =
  | null
  | boolean
  | number
  | string
  | JsonValue[]
  | { [key: string]: JsonValue };
type JsonObject = { [key: string]: JsonValue };

type GitHubIssueState = "open" | "closed";
type GitHubStateReason = "completed" | "not_planned";

type GitHubRepository = {
  full_name?: unknown;
};

type GitHubIssue = {
  number?: unknown;
  state?: unknown;
  state_reason?: unknown;
  closed_at?: unknown;
};

type GitHubIssuesPayload = {
  action?: unknown;
  repository?: unknown;
  issue?: unknown;
};

type IssueStateUpdate = {
  github_state: GitHubIssueState;
  github_state_reason: GitHubStateReason | null;
  github_closed_at: string | null;
  github_synced_at: string;
};

type SupabaseAdminClient = SupabaseClient<any, "public", any>;

const SIGNATURE_PREFIX = "sha256=";
const WATCHED_ACTIONS = new Set(["closed", "reopened"]);

function jsonResponse(body: JsonObject, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json; charset=utf-8" },
  });
}

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

function requiredEnv(name: string): string {
  const value = Deno.env.get(name);
  if (!value) throw new Error(`Missing required environment variable: ${name}`);
  return value;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value && typeof value === "object" && !Array.isArray(value));
}

function readString(value: unknown): string | null {
  return typeof value === "string" && value.trim().length > 0 ? value : null;
}

function readNumber(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function normalizeSignatureHeader(value: string | null): string | null {
  if (!value?.startsWith(SIGNATURE_PREFIX)) return null;
  return value.slice(SIGNATURE_PREFIX.length).toLowerCase();
}

function hexToBytes(hex: string): Uint8Array | null {
  if (!/^[0-9a-f]+$/i.test(hex) || hex.length % 2 !== 0) return null;

  const bytes = new Uint8Array(hex.length / 2);
  for (let index = 0; index < bytes.length; index += 1) {
    bytes[index] = Number.parseInt(hex.slice(index * 2, index * 2 + 2), 16);
  }
  return bytes;
}

function timingSafeEqual(left: Uint8Array, right: Uint8Array): boolean {
  if (left.length !== right.length) return false;

  let diff = 0;
  for (let index = 0; index < left.length; index += 1) {
    diff |= left[index] ^ right[index];
  }
  return diff === 0;
}

async function verifySignature(
  payload: ArrayBuffer,
  signatureHeader: string | null,
  secret: string,
): Promise<boolean> {
  const signatureHex = normalizeSignatureHeader(signatureHeader);
  if (!signatureHex || !secret) return false;

  const provided = hexToBytes(signatureHex);
  if (!provided) return false;

  const key = await crypto.subtle.importKey(
    "raw",
    new TextEncoder().encode(secret),
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign"],
  );
  const expected = new Uint8Array(
    await crypto.subtle.sign("HMAC", key, payload),
  );
  return timingSafeEqual(expected, provided);
}

function parsePayload(rawBody: Uint8Array): GitHubIssuesPayload {
  const text = new TextDecoder().decode(rawBody);
  const parsed: unknown = JSON.parse(text);
  if (!isRecord(parsed)) {
    throw new Error("Webhook payload must be a JSON object");
  }
  return parsed as GitHubIssuesPayload;
}

function buildIssueStateUpdate(payload: GitHubIssuesPayload): {
  repoFullName: string;
  issueNumber: number;
  action: string;
  update: IssueStateUpdate;
} | null {
  const action = readString(payload.action);
  if (!action || !WATCHED_ACTIONS.has(action)) return null;

  const repository = isRecord(payload.repository)
    ? (payload.repository as GitHubRepository)
    : null;
  const issue = isRecord(payload.issue) ? (payload.issue as GitHubIssue) : null;
  const repoFullName = readString(repository?.full_name);
  const issueNumber = readNumber(issue?.number);
  const issueState = readString(issue?.state);
  const stateReason = readString(issue?.state_reason);
  const closedAt = readString(issue?.closed_at);

  if (!repoFullName || issueNumber === null) {
    throw new Error(
      "Webhook payload missing repository.full_name or issue.number",
    );
  }

  if (action === "reopened" || issueState === "open") {
    return {
      repoFullName,
      issueNumber,
      action,
      update: {
        github_state: "open",
        github_state_reason: null,
        github_closed_at: null,
        github_synced_at: new Date().toISOString(),
      },
    };
  }

  if (action === "closed" || issueState === "closed") {
    const normalizedReason: GitHubStateReason = stateReason === "not_planned"
      ? "not_planned"
      : "completed";

    return {
      repoFullName,
      issueNumber,
      action,
      update: {
        github_state: "closed",
        github_state_reason: normalizedReason,
        github_closed_at: closedAt,
        github_synced_at: new Date().toISOString(),
      },
    };
  }

  return null;
}

const ACTIVE_BUILDER_STATUSES = [
  "queued",
  "in_progress",
  "waiting_for_merge",
  "dispatched",
] as const;

const HUB_OWNER = "your-org";
const HUB_REPO = "conductor";
const GITHUB_API = "https://api.github.com";
const GITHUB_API_VERSION = "2022-11-28";
const ACTIONS_RUN_URL_PATTERN =
  /^https:\/\/github\.com\/([^/]+)\/([^/]+)\/actions\/runs\/(\d+)(?:\/|$)/;
const HUB_WORKFLOWS_FOR_ISSUE = [
  "ai-issue-to-spec-dispatch.yml",
  "ai-issue-to-pr-dispatch.yml",
] as const;
const HUB_RUN_STATUSES = ["in_progress", "queued", "waiting", "pending"];

export type GitHubRunTarget = {
  owner: string;
  repo: string;
  runId: string;
};

export type BuilderCancelResult = {
  pipelines: number;
  stages: number;
  github_runs: number;
};

export function parseActionsRunUrl(
  url: string | null | undefined,
): GitHubRunTarget | null {
  if (!url) return null;
  const match = ACTIONS_RUN_URL_PATTERN.exec(url.trim());
  if (!match) return null;
  return { owner: match[1], repo: match[2], runId: match[3] };
}

export function hubRunMatchesIssue(
  runName: string,
  repository: string,
  issueNumber: number,
): boolean {
  const needle = `${repository}#${issueNumber}`;
  const index = runName.indexOf(needle);
  if (index < 0) return false;
  const after = runName[index + needle.length];
  return after === undefined || !/\d/.test(after);
}

function githubHeaders(token: string): Record<string, string> {
  return {
    Authorization: `Bearer ${token}`,
    Accept: "application/vnd.github+json",
    "X-GitHub-Api-Version": GITHUB_API_VERSION,
  };
}

function runTargetFromStage(stage: {
  github_run_id?: unknown;
  github_run_url?: unknown;
}): GitHubRunTarget | null {
  const fromUrl = parseActionsRunUrl(readString(stage.github_run_url));
  if (fromUrl) return fromUrl;
  const runId =
    readString(stage.github_run_id) ??
    (typeof stage.github_run_id === "number" &&
        Number.isFinite(stage.github_run_id)
      ? String(stage.github_run_id)
      : null);
  if (!runId || !/^\d+$/.test(runId)) return null;
  return { owner: HUB_OWNER, repo: HUB_REPO, runId };
}

function uniqueRunTargets(targets: GitHubRunTarget[]): GitHubRunTarget[] {
  const seen = new Set<string>();
  const out: GitHubRunTarget[] = [];
  for (const target of targets) {
    const key = `${target.owner}/${target.repo}/${target.runId}`;
    if (seen.has(key)) continue;
    seen.add(key);
    out.push(target);
  }
  return out;
}

async function cancelGitHubActionsRun(
  token: string,
  target: GitHubRunTarget,
): Promise<boolean> {
  const response = await fetch(
    `${GITHUB_API}/repos/${target.owner}/${target.repo}/actions/runs/${target.runId}/cancel`,
    { method: "POST", headers: githubHeaders(token) },
  );
  if (response.ok || response.status === 202 || response.status === 409) {
    return true;
  }
  console.error(
    "cancel github actions run failed",
    target,
    response.status,
    (await response.text()).slice(0, 200),
  );
  return false;
}

async function listMatchingHubRuns(
  token: string,
  repository: string,
  issueNumber: number,
): Promise<GitHubRunTarget[]> {
  const matches: GitHubRunTarget[] = [];
  for (const workflowId of HUB_WORKFLOWS_FOR_ISSUE) {
    for (const status of HUB_RUN_STATUSES) {
      const response = await fetch(
        `${GITHUB_API}/repos/${HUB_OWNER}/${HUB_REPO}/actions/workflows/${workflowId}/runs` +
          `?status=${status}&per_page=50`,
        { headers: githubHeaders(token) },
      );
      if (!response.ok) continue;
      const data: unknown = await response.json();
      const runs =
        isRecord(data) && Array.isArray(data.workflow_runs)
          ? data.workflow_runs
          : [];
      for (const run of runs) {
        if (!isRecord(run)) continue;
        const name = `${readString(run.display_title) ?? ""} ${
          readString(run.name) ?? ""
        }`;
        if (!hubRunMatchesIssue(name, repository, issueNumber)) continue;
        const runId = readNumber(run.id);
        if (runId === null) continue;
        matches.push({
          owner: HUB_OWNER,
          repo: HUB_REPO,
          runId: String(runId),
        });
      }
    }
  }
  return matches;
}

export async function cancelBuilderPipelinesForClosedIssue(
  supabase: SupabaseAdminClient,
  repository: string,
  issueNumber: number,
  deps: {
    cancelGitHubRun?: (target: GitHubRunTarget) => Promise<boolean>;
    listMatchingHubRuns?: () => Promise<GitHubRunTarget[]>;
  } = {},
): Promise<BuilderCancelResult> {
  const { data: pipelines, error: pipelineError } = await supabase
    .from("builder_pipeline_runs")
    .select("pipeline_run_id,overall_status")
    .eq("repository", repository)
    .eq("source_issue_number", issueNumber)
    .in("overall_status", [...ACTIVE_BUILDER_STATUSES]);

  if (pipelineError) {
    throw new Error(
      `Failed to load builder pipelines: ${pipelineError.message}`,
    );
  }

  const pipelineRows = Array.isArray(pipelines) ? pipelines : [];
  const now = new Date().toISOString();
  const reason =
    `Issue #${issueNumber} was closed; cancelling in-progress runs.`;
  const runTargets: GitHubRunTarget[] = [];
  let stagesCancelled = 0;

  for (const pipeline of pipelineRows) {
    if (!isRecord(pipeline)) continue;
    const pipelineRunId = readString(pipeline.pipeline_run_id);
    if (!pipelineRunId) continue;

    const { data: stages, error: stageError } = await supabase
      .from("builder_workflow_runs")
      .select("github_run_id,github_run_url,status")
      .eq("pipeline_run_id", pipelineRunId)
      .in("status", [...ACTIVE_BUILDER_STATUSES]);
    if (stageError) {
      throw new Error(
        `Failed to load builder workflow runs: ${stageError.message}`,
      );
    }

    const stageRows = Array.isArray(stages) ? stages : [];
    for (const stage of stageRows) {
      if (!isRecord(stage)) continue;
      const target = runTargetFromStage(stage);
      if (target) runTargets.push(target);
    }

    const { error: stageUpdateError } = await supabase
      .from("builder_workflow_runs")
      .update({
        status: "cancelled",
        error_summary: reason,
        finished_at: now,
        updated_at: now,
      })
      .eq("pipeline_run_id", pipelineRunId)
      .in("status", [...ACTIVE_BUILDER_STATUSES]);
    if (stageUpdateError) {
      throw new Error(
        `Failed to cancel builder workflow runs: ${stageUpdateError.message}`,
      );
    }
    stagesCancelled += stageRows.length;

    const { error: pipelineUpdateError } = await supabase
      .from("builder_pipeline_runs")
      .update({
        overall_status: "cancelled",
        updated_at: now,
      })
      .eq("pipeline_run_id", pipelineRunId);
    if (pipelineUpdateError) {
      throw new Error(
        `Failed to cancel builder pipeline: ${pipelineUpdateError.message}`,
      );
    }

    const { error: jobUpdateError } = await supabase
      .from("ci_browser_jobs")
      .update({
        status: "cancelled",
        result_text: reason,
        updated_at: now,
      })
      .eq("dashboard->>pipeline_run_id", pipelineRunId)
      .in("status", ["pending", "running", "interrupted"]);
    if (jobUpdateError) {
      throw new Error(
        `Failed to cancel agent jobs: ${jobUpdateError.message}`,
      );
    }
  }

  const extraRuns = deps.listMatchingHubRuns
    ? await deps.listMatchingHubRuns()
    : [];
  const targets = uniqueRunTargets([...runTargets, ...extraRuns]);
  const cancelGitHubRun = deps.cancelGitHubRun;
  let githubRuns = 0;
  if (cancelGitHubRun) {
    for (const target of targets) {
      if (await cancelGitHubRun(target)) githubRuns += 1;
    }
  }

  return {
    pipelines: pipelineRows.length,
    stages: stagesCancelled,
    github_runs: githubRuns,
  };
}

async function githubCancelDeps(
  repository: string,
  issueNumber: number,
): Promise<{
  cancelGitHubRun?: (target: GitHubRunTarget) => Promise<boolean>;
  listMatchingHubRuns?: () => Promise<GitHubRunTarget[]>;
}> {
  if (!isAppConfigured()) return {};
  try {
    const token = await mintInstallationToken(HUB_OWNER);
    return {
      cancelGitHubRun: (target) => cancelGitHubActionsRun(token, target),
      listMatchingHubRuns: () =>
        listMatchingHubRuns(token, repository, issueNumber),
    };
  } catch (error) {
    console.error("builder run cancel: github token mint failed", error);
    return {};
  }
}

function createSupabaseAdmin(): SupabaseAdminClient {
  return createClient(
    requiredEnv("SUPABASE_URL"),
    requiredEnv("SUPABASE_SERVICE_ROLE_KEY"),
    {
      auth: {
        persistSession: false,
        autoRefreshToken: false,
      },
    },
  );
}

async function applyIssueStateUpdate(
  supabase: SupabaseAdminClient,
  repoFullName: string,
  issueNumber: number,
  update: IssueStateUpdate,
): Promise<number> {
  const { data, error } = await supabase
    .from("bughunt_tasks")
    .update(update)
    .eq("github_repository", repoFullName)
    .eq("github_issue_number", issueNumber)
    .select("id");

  if (error) throw new Error(`Failed to update bughunt task: ${error.message}`);
  return Array.isArray(data) ? data.length : 0;
}

export async function handler(req: Request): Promise<Response> {
  try {
    if (req.method === "GET") {
      return jsonResponse({
        status: "ok",
        function: "sync-github-issue-state",
      });
    }

    if (req.method !== "POST") {
      return jsonResponse({ error: "Method not allowed" }, 405);
    }

    const eventName = req.headers.get("x-github-event");
    const rawBody = await req.arrayBuffer();
    const secret = requiredEnv("GITHUB_WEBHOOK_SECRET");
    const validSignature = await verifySignature(
      rawBody,
      req.headers.get("x-hub-signature-256"),
      secret,
    );

    if (!validSignature) {
      return jsonResponse({ error: "Invalid webhook signature" }, 401);
    }

    if (eventName && eventName !== "issues") {
      return jsonResponse({ status: "ignored", reason: "unsupported_event" });
    }

    const payload = parsePayload(new Uint8Array(rawBody));
    const parsed = buildIssueStateUpdate(payload);
    if (!parsed) {
      return jsonResponse({ status: "ignored", reason: "unsupported_action" });
    }

    const supabase = createSupabaseAdmin();
    const matchedRows = await applyIssueStateUpdate(
      supabase,
      parsed.repoFullName,
      parsed.issueNumber,
      parsed.update,
    );

    let builderCancel: BuilderCancelResult = {
      pipelines: 0,
      stages: 0,
      github_runs: 0,
    };
    if (parsed.action === "closed") {
      try {
        builderCancel = await cancelBuilderPipelinesForClosedIssue(
          supabase,
          parsed.repoFullName,
          parsed.issueNumber,
          await githubCancelDeps(parsed.repoFullName, parsed.issueNumber),
        );
      } catch (error) {
        console.error("builder pipeline cancel failed", error);
      }
    }

    return jsonResponse({
      status: "ok",
      action: parsed.action,
      repository: parsed.repoFullName,
      issue_number: parsed.issueNumber,
      matched_rows: matchedRows,
      cancelled_pipelines: builderCancel.pipelines,
      cancelled_stages: builderCancel.stages,
      cancelled_github_runs: builderCancel.github_runs,
    });
  } catch (error) {
    console.error("sync-github-issue-state request failed", error);
    return jsonResponse({ status: "error", error: errorMessage(error) }, 500);
  }
}

if (import.meta.main) {
  Deno.serve(handler);
}
