# BuildShip Workflows Supabase Edge Function

This document explains the `sync-buildship-workflows` Supabase Edge Function
used to populate the API Builder read-only Supabase index.

## What It Does

`sync-buildship-workflows` indexes BuildShip workflows from the configured
GitHub repository into the `buildship_workflow_files` table.

The function:

- reads workflow files from `your-org/your-api-repo` by default
- syncs the configured BuildShip branches
- stores one indexed row per workflow
- upserts into `public.buildship_workflow_files`
- records source metadata such as repo, branch, and commit SHA
- runs the sync as a background task after returning `202 Accepted`

The API Builder read-only agent reads this table when
`BUILDSHIP_DB_BACKEND=supabase`, which avoids rebuilding local SQLite indexes
on agent startup.

## Source Files

- Function entrypoint: `supabase/functions/sync-buildship-workflows/index.ts`
- Shared implementation: `supabase/functions/_shared/buildship-workflows-sync.ts`
- Table migration: `supabase/migrations/20260513035649_buildship_workflow_files.sql`
- Local env example: `supabase/functions/sync-buildship-workflows/.env.example`

## Runtime Behavior

The HTTP request does not wait for the full ingestion to finish. The function
uses `EdgeRuntime.waitUntil(...)` to enqueue the sync in the background and
returns a `202 Accepted` response.

Important: background execution is still subject to Supabase Edge Runtime CPU,
memory, and wall-clock limits. If the ingestion gets too large, logs such as
`CPU time soft limit reached` or `wall clock duration warning` can still appear.
Those warnings mean the work should be reduced, chunked, or made resumable.

## Required Secrets

For hosted Supabase, set secrets with the Supabase CLI:

```bash
supabase secrets set CONDUCTOR_GITHUB_APP_ID=your_github_app_id
supabase secrets set CONDUCTOR_GITHUB_APP_PRIVATE_KEY="$(cat app-private-key.pem)"
supabase secrets set BUILDSHIP_GITHUB_OWNER=your-org
supabase secrets set BUILDSHIP_GITHUB_REPO=your-api-repo
supabase secrets set BUILDSHIP_SUPPORTED_BRANCHES=your-service-production,your-service-staging
supabase secrets set BUILDSHIP_WORKFLOWS_DIR_PATH=workflows
supabase secrets set BUILDSHIP_SUPABASE_TABLE=buildship_workflow_files
supabase secrets set BUILDSHIP_SYNC_BATCH_SIZE=25
```

For local development, copy or create `supabase/functions/.env` with equivalent
values. A starter example is available at
`supabase/functions/sync-buildship-workflows/.env.example`.

At minimum, local function testing needs:

```bash
CONDUCTOR_GITHUB_APP_ID=your_github_app_id
CONDUCTOR_GITHUB_APP_PRIVATE_KEY="-----BEGIN RSA PRIVATE KEY-----\n...\n-----END RSA PRIVATE KEY-----"
SUPABASE_URL=http://127.0.0.1:54321
SUPABASE_SERVICE_ROLE_KEY=your_local_service_role_or_secret_key
```

## Local Testing

Start the local Supabase stack:

```bash
supabase start
```

Serve the Edge Functions locally with the shared env file:

```bash
supabase functions serve --env-file supabase/functions/.env
```

When the function server starts, it should list:

```text
http://127.0.0.1:54321/functions/v1/sync-buildship-workflows
```

## Trigger Local Ingestion

Trigger the sync with a POST request:

```bash
curl -i --location --request POST 'http://127.0.0.1:54321/functions/v1/sync-buildship-workflows' \
  --header 'apikey: sb_secret_xxxxxx' \
  --header 'Content-Type: application/json' \
  --data '{}'
```

Use the local secret key shown by `supabase start` or `supabase status` in place
of `sb_secret_xxxxxx`.

A successful trigger returns `202 Accepted` with a body similar to:

```json
{
  "status": "accepted",
  "running": true,
  "started_at": "2026-05-13T15:00:00.000Z"
}
```

## Check Sync Status

The function also supports `GET` for runtime status:

```bash
curl -i --location 'http://127.0.0.1:54321/functions/v1/sync-buildship-workflows' \
  --header 'apikey: sb_secret_xxxxxx'
```

The response includes whether a sync is currently running and the last recorded
result for the current function isolate:

```json
{
  "status": "ok",
  "running": false,
  "last_sync_started_at": "2026-05-13T15:00:00.000Z",
  "last_sync_completed_at": "2026-05-13T15:02:30.000Z",
  "last_result": {
    "status": "ok"
  }
}
```

Because this status is stored in the Edge Function isolate memory, it is useful
for local debugging but should not be treated as durable state.

## Deploy To Supabase

Deploy the function with the Supabase CLI:

```bash
supabase functions deploy sync-buildship-workflows
```

Make sure the database migration for `buildship_workflow_files` has been applied
before running the deployed ingestion.

For a hosted project, trigger the deployed function with the project function
URL:

```bash
curl -i --location --request POST 'https://<project-ref>.supabase.co/functions/v1/sync-buildship-workflows' \
  --header 'apikey: sb_secret_xxxxxx' \
  --header 'Content-Type: application/json' \
  --data '{}'
```

Replace `<project-ref>` and `sb_secret_xxxxxx` with the target Supabase project
reference and secret key.

## Useful Logs

Watch for these log messages while testing:

- `sync config loaded`: confirms repository, branches, table, and batch size
- `branch sync started`: confirms each branch is being processed
- `workflow tree loaded`: confirms GitHub tree discovery worked
- `existing indexed branch status loaded`: shows current DB row count and source SHA
- `workflow rows built`: shows how many rows are ready to upsert
- `workflow rows upserted`: confirms writes to Supabase completed
- `stale rows cleanup completed`: confirms removed rows were cleaned up

If ingestion returns `partial_failure`, check the `failures` array in the logs
for the file path and error message.
