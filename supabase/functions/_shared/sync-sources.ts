// Helpers for config-driven, multi-source sync Edge Functions.
//
// Generic sync functions (sync-xano-files,
// sync-business-rules) read the list of GitHub repositories they index from a
// JSON array environment variable, e.g.
//
//   XANO_SYNC_SOURCES='[{"repo":"your-org/your-xano-repo"}]'
//
// Each entry is an object. `repo` is required and may be either "owner/name"
// or just "name" combined with a separate `owner` field. Other keys are
// kind-specific (branch, sourceDir, scope, ...).
//
// A POST body of {"source": "owner/name"} (or {"source": "<scope>"} for
// business rules) limits a run to the matching source(s), which lets operators
// schedule one cron job per source if a single run would be too long.

export type SyncSourceEntry = Record<string, unknown>;

export type SyncSourceResult = {
  source: string;
  status: string;
  [key: string]: unknown;
};

/** Parse a JSON array env var into source entries. Unset/blank → []. */
export function parseSyncSources(
  raw: string | undefined | null,
  envName: string,
): SyncSourceEntry[] {
  const text = (raw ?? "").trim();
  if (!text) return [];

  let parsed: unknown;
  try {
    parsed = JSON.parse(text);
  } catch (error) {
    throw new Error(
      `${envName} must be a JSON array of source objects: ${
        error instanceof Error ? error.message : String(error)
      }`,
    );
  }

  if (!Array.isArray(parsed)) {
    throw new Error(`${envName} must be a JSON array of source objects`);
  }

  return parsed.map((entry, index) => {
    if (typeof entry !== "object" || entry === null || Array.isArray(entry)) {
      throw new Error(`${envName}[${index}] must be an object`);
    }
    return entry as SyncSourceEntry;
  });
}

/** Read and parse a JSON array env var of sources. */
export function readSyncSources(envName: string): SyncSourceEntry[] {
  return parseSyncSources(Deno.env.get(envName), envName);
}

/** Return a trimmed string field, or `fallback` when missing/blank. */
export function sourceString(
  entry: SyncSourceEntry,
  key: string,
  fallback = "",
): string {
  const value = entry[key];
  if (typeof value === "string" && value.trim()) return value.trim();
  return fallback;
}

/** Return a string[] field (array or comma-separated string), or `fallback`. */
export function sourceStringList(
  entry: SyncSourceEntry,
  key: string,
  fallback: string[],
): string[] {
  const value = entry[key];
  const items = Array.isArray(value)
    ? value.filter((item): item is string => typeof item === "string")
    : typeof value === "string"
    ? value.split(",")
    : null;
  if (!items) return fallback;
  const cleaned = items.map((item) => item.trim()).filter(Boolean);
  return cleaned.length > 0 ? cleaned : fallback;
}

/** Resolve `{owner, repo}` from an entry's `repo` ("owner/name") + `owner`. */
export function resolveOwnerRepo(
  entry: SyncSourceEntry,
  envName: string,
  index: number,
): { owner: string; repo: string } {
  const repoField = sourceString(entry, "repo");
  const ownerField = sourceString(entry, "owner");

  if (repoField.includes("/")) {
    const [owner, repo, ...rest] = repoField.split("/");
    if (!owner || !repo || rest.length > 0) {
      throw new Error(
        `${envName}[${index}].repo must be "owner/name", got ${repoField}`,
      );
    }
    return { owner, repo };
  }

  if (!repoField || !ownerField) {
    throw new Error(
      `${envName}[${index}] needs "repo": "owner/name" (or "owner" + "repo")`,
    );
  }
  return { owner: ownerField, repo: repoField };
}

/** Parse a positive integer env var, falling back on invalid values. */
export function positiveIntEnv(name: string, fallback: number): number {
  const value = Number(Deno.env.get(name) ?? fallback);
  return Number.isFinite(value) && value > 0 ? Math.floor(value) : fallback;
}

/**
 * Read an optional `{"source": "..."}` selector from a POST body.
 * Empty/invalid bodies return null (sync every configured source).
 */
export async function readRequestedSource(
  req: Request,
): Promise<string | null> {
  let text = "";
  try {
    text = (await req.text()).trim();
  } catch (_error) {
    return null;
  }
  if (!text) return null;

  try {
    const body = JSON.parse(text) as unknown;
    if (typeof body === "object" && body !== null && !Array.isArray(body)) {
      const source = (body as Record<string, unknown>).source;
      if (typeof source === "string" && source.trim()) return source.trim();
    }
  } catch (_error) {
    return null;
  }
  return null;
}

/** Keep configs whose keys match `requested` (null keeps all). */
export function selectSources<T>(
  configs: T[],
  requested: string | null,
  keys: (config: T) => string[],
): T[] {
  if (!requested) return configs;
  return configs.filter((config) => keys(config).includes(requested));
}

/**
 * Run `syncOne` for each config sequentially; a failing source does not stop
 * the others. Returns per-source results plus an aggregate status.
 */
export async function runForEachSource<T>(
  configs: T[],
  label: (config: T) => string,
  syncOne: (config: T) => Promise<Record<string, unknown>>,
  onError: (source: string, error: unknown) => void,
): Promise<{ status: string; sources: SyncSourceResult[] }> {
  const sources: SyncSourceResult[] = [];

  for (const config of configs) {
    const source = label(config);
    try {
      const result = await syncOne(config);
      sources.push({ ...result, source, status: String(result.status ?? "ok") });
    } catch (error) {
      onError(source, error);
      sources.push({
        source,
        status: "error",
        error: error instanceof Error ? error.message : String(error),
      });
    }
  }

  return { status: aggregateStatus(sources), sources };
}

export function aggregateStatus(sources: Array<{ status: string }>): string {
  if (sources.length === 0) return "skipped";
  const failed = sources.filter((source) =>
    source.status === "error" || source.status === "partial_failure"
  ).length;
  if (failed === 0) return "ok";
  return failed === sources.length && sources.every((s) => s.status === "error")
    ? "error"
    : "partial_failure";
}
