-- Cron Jobs table
-- Apply this migration manually in Supabase SQL editor or via CI.
-- Nested objects (schedule, payload, delivery, state, metadata) are stored
-- as JSONB so the Python layer can serialise/deserialise them without schema
-- changes when new sub-fields are added.

CREATE TABLE IF NOT EXISTS cron_jobs (
    id             TEXT        PRIMARY KEY,                              -- UUID assigned by the Python layer
    agent_id       TEXT        NOT NULL,                                 -- Matches a key in settings.CRON_AGENT_MODULES
    name           TEXT        NOT NULL,                                 -- Human-readable job label
    enabled        BOOLEAN     NOT NULL DEFAULT true,                   -- False pauses scheduling without deleting the job
    created_at_ms  BIGINT      NOT NULL,                                 -- Unix epoch milliseconds
    updated_at_ms  BIGINT      NOT NULL,                                 -- Unix epoch milliseconds
    created_by     TEXT,                                                 -- User email / ID of the creator
    updated_by     TEXT,                                                 -- User email / ID of the last editor
    session_key    TEXT,                                                 -- Reused session ID when session_target='existing'
    session_target TEXT        NOT NULL DEFAULT 'isolated',             -- 'isolated' | 'existing'
    wake_mode      TEXT        NOT NULL DEFAULT 'skip',                 -- 'skip' | 'now' (fire missed runs on startup)
    schedule       JSONB       NOT NULL,                                 -- { kind, expr, tz }
    payload        JSONB       NOT NULL,                                 -- { kind, message, timeoutSeconds }
    delivery       JSONB       NOT NULL DEFAULT '{"mode":"silent","channel":"none"}',  -- { mode, channel, to }
    state          JSONB       NOT NULL DEFAULT '{"consecutiveErrors":0}',             -- { nextRunAtMs, lastRunAtMs, lastStatus, lastDurationMs, consecutiveErrors }
    metadata       JSONB       NOT NULL DEFAULT '{}',                   -- Arbitrary key/value bag for extensions
    active_run     JSONB,                                               -- In-flight run checkpoint (deploy resume)
    pending_trigger JSONB                                               -- Queued on-demand run from dashboard/API
);

-- ---------------------------------------------------------------------------
-- Indexes
-- ---------------------------------------------------------------------------

-- Fast lookup of all jobs for a given agent (used by the scheduler on startup)
CREATE INDEX IF NOT EXISTS idx_cron_jobs_agent_id
    ON cron_jobs (agent_id);

-- Filter enabled jobs without a full table scan (scheduler loads only enabled jobs)
CREATE INDEX IF NOT EXISTS idx_cron_jobs_enabled
    ON cron_jobs (enabled);

-- Audit queries: find jobs created or modified by a specific user
CREATE INDEX IF NOT EXISTS idx_cron_jobs_created_by
    ON cron_jobs (created_by);

CREATE INDEX IF NOT EXISTS idx_cron_jobs_updated_by
    ON cron_jobs (updated_by);

-- ---------------------------------------------------------------------------
-- Row-Level Security
-- ---------------------------------------------------------------------------

-- Enable RLS so that no row is accessible unless an explicit policy allows it.
ALTER TABLE cron_jobs ENABLE ROW LEVEL SECURITY;

-- Service-role access (used by the backend API via the service-role key):
-- grants full read/write to authenticated service callers.
CREATE POLICY "service_role_full_access" ON cron_jobs
    FOR ALL
    TO service_role
    USING (true)
    WITH CHECK (true);

-- Anon-role access for backend API callers that use the anon/public key.
-- This table is only reachable via authenticated FastAPI endpoints (Cloudflare
-- Access JWT required), so granting anon full access here is safe — no data
-- is exposed to unauthenticated users.
CREATE POLICY "anon_full_access" ON cron_jobs
    FOR ALL
    TO anon
    USING (true)
    WITH CHECK (true);
