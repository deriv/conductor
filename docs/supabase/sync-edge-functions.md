# Knowledge-Base Sync Edge Functions

Conductor keeps several read-only knowledge bases in Supabase so agents can
query source code and rules without cloning repositories. Each
knowledge base is filled by a Supabase Edge Function that reads files from
GitHub (via the GitHub App, see `_shared/github-app-auth.ts`) and upserts them
into a table.

The functions are **generic and config-driven**: the repositories they index
come from environment variables, not from code. Nothing in the repository
names your internal services.

## Function Catalog

| Function | Table | Sources configured by | Default schedule |
| --- | --- | --- | --- |
| `sync-xano-files` | `xano_files` | `XANO_SYNC_SOURCES` (JSON array) | every 30 min |
| `sync-business-rules` | `business_rule_files` | `BUSINESS_RULES_SYNC_SOURCES` (JSON array) | every 5 min |
| `sync-m2m-auth` | `m2m_auth_files` | `M2M_AUTH_GITHUB_OWNER` / `M2M_AUTH_GITHUB_REPO` | every 30 min |
| `sync-service-dependency-graph` | `service_dependency_edges` | `SERVICE_DEPENDENCY_GITHUB_OWNER` / `SERVICE_DEPENDENCY_GITHUB_REPO` | every 30 min |
| `sync-core-openapi` | `openapi_endpoints` | `CORE_OPENAPI_GITHUB_*` (repo + comma-separated paths) | every 5 min |
| `sync-buildship-core-api` | `buildship_core_api_files` | `INCIDENT_KB_*` | every 30 min |
| `sync-buildship-workflows` | `buildship_workflow_files` | `BUILDSHIP_*` (see `buildship-workflows-edge-function.md`) | every 30 min |
| `sync-builder-repository-specs`, `sync-builder-github-issues` | builder tables | `builder_repository_spec_sync_settings` | every 5 min |
| `sync-github-issue-state` | bughunt tables | GitHub webhook | on webhook |

Each function directory has an `.env.example` listing its variables.

## Multi-Source Functions

`sync-xano-files` and `sync-business-rules` each index
any number of repositories. Shared logic lives in:

- `supabase/functions/_shared/xano-files-sync.ts`
- `supabase/functions/_shared/business-rules-sync.ts`
- `supabase/functions/_shared/sync-sources.ts` (source parsing, per-source
  error isolation, `{"source": ...}` selector)

### Source lists

Sources are a JSON array of objects. `repo` is required and is written as
`"owner/name"`. Omit `branch` to use the repository's default branch.

```bash
# Xano workspaces → xano_files (one row per .xs file, keyed by source_repo)
XANO_SYNC_SOURCES='[
  {"repo": "your-org/your-xano-repo"},
  {"repo": "your-org/your-other-xano-repo", "branch": "main", "sourceDir": "apis",
   "fileExtensions": [".xs"]}
]'

# GoRules repos → business_rule_files (keyed by scope; scopes must be unique)
BUSINESS_RULES_SYNC_SOURCES='[
  {"repo": "your-org/your-business-rules-repo", "rulesDirPath": "rules",
   "scope": "example", "projectId": "your-gorules-project-id"}
]'
```

| Kind | Per-source keys |
| --- | --- |
| Xano | `repo`, `branch`, `sourceDir`, `fileExtensions` (default `XANO_SYNC_FILE_EXTENSIONS` or `.xs`) |
| Business rules | `repo`, `branch`, `rulesDirPath` (default `rules`), `scope` (default repo name), `projectId` |

Shared optional variables: `XANO_SUPABASE_TABLE`, `XANO_SYNC_BATCH_SIZE`,
`BUSINESS_RULES_SUPABASE_TABLE`, `BUSINESS_RULES_SYNC_BATCH_SIZE`.
This distribution does not include database schema files. GoRules content is
whatever repository you list in `BUSINESS_RULES_SYNC_SOURCES`.

### Behavior

- `POST` returns `202 Accepted` and runs the sync in the background
  (`EdgeRuntime.waitUntil`). `GET` returns the last result held in the isolate.
- Sources are synced one after another. A failing source is reported with
  `status: "error"` and does not stop the others. The overall status is `ok`,
  `partial_failure`, `error`, or `skipped` (no sources configured).
- For each source the function skips work when the latest commit SHA (and, for
  file catalogs, the row count) already matches what is stored. Rows for files
  removed from the repository are deleted only when every file in that source
  fetched successfully.
- A `POST` body of `{"source": "owner/name"}` (or a business-rules `scope`)
  limits the run to that source. Use it if one run over all sources would
  exceed the Edge Runtime wall-clock limit: schedule one cron job per source.

Example result:

```json
{
  "status": "ok",
  "source_count": 2,
  "sources": [
    {"source": "your-org/your-xano-repo", "status": "skipped", "source_sha": "abc1234"},
    {"source": "your-org/your-other-xano-repo", "status": "ok", "scanned_files": 215,
     "successful_files": 215, "failed_files": 0, "deleted_stale_rows": 0}
  ],
  "duration_seconds": 12.4
}
```

## Agent Access

- Xano: `src/tools/xano_files_kb.py` (`xano_kb_*` tools take a `source_repo`).
  Only repositories in the `XANO_SERVICE_REPOS` setting (a JSON object mapping
  alias to `owner/repo`) can be queried. `XANO_DEFAULT_SOURCE_REPO` selects the
  repository bound to the `xano_*` tool set, and `XANO_SEARCH_MAX_LIMIT` caps
  result counts. Keep `XANO_SERVICE_REPOS` aligned with `XANO_SYNC_SOURCES`.
- M2M auth: `src/tools/m2m_auth_kb_tools.py`. Set `M2M_AUTH_SOURCE_REPO` to the
  `owner/repo` that `sync-m2m-auth` writes.
- OpenAPI: `src/tools/home_openapi_tool.py`.

## Scheduling

All cron jobs are defined in one place:
`supabase/migrations/20260722053436_recreate_all_sync_cron_jobs.sql`
(`public.register_sync_cron_jobs()`). Jobs read the project URL and secret key
from Supabase Vault at run time:

```sql
SELECT vault.create_secret('https://<project-ref>.supabase.co', 'project_url');
SELECT vault.create_secret('sb_secret_...', 'secret_key');
SELECT public.register_sync_cron_jobs();
```

To add or change jobs (for example one job per source with a `{"source": ...}`
body), re-create that function with an extended job list in a new migration,
then run `SELECT public.register_sync_cron_jobs();`.

## Local Testing

```bash
supabase start
supabase migration up
supabase functions serve --env-file supabase/functions/.env

curl -i -X POST 'http://127.0.0.1:54321/functions/v1/sync-xano-files' \
  --header 'apikey: sb_secret_xxxxxx' \
  --header 'Content-Type: application/json' \
  --data '{"source": "your-org/your-xano-repo"}'

curl -i 'http://127.0.0.1:54321/functions/v1/sync-xano-files' \
  --header 'apikey: sb_secret_xxxxxx'
```

Use the local secret key shown by `supabase status` in place of
`sb_secret_xxxxxx`. The isolate-held `GET` status is for debugging only and
is not durable.

## Deploy

```bash
supabase db push
supabase secrets set XANO_SYNC_SOURCES='[{"repo":"your-org/your-xano-repo"}]'
supabase functions deploy sync-xano-files sync-business-rules
```
