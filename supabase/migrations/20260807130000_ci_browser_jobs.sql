-- CI browser job queue — lets GitHub Actions dispatch workflows hand a
-- single agent turn to conductor-server without needing network access into
-- the conductor cluster.
--
-- discovery_agent/spec_agent/spec_coder_agent register browser_tool, which
-- only reaches openclaw-browser:18788 from inside the conductor Kubernetes
-- namespace. The GitHub Actions runner (CONDUCTOR_RUNNER) has no path
-- there, and neither a Slack-relay trigger nor the cron "run now" endpoint
-- worked around it (both live behind the same network wall, or in the
-- Slack case, Slack itself suppresses self-authored trigger events).
--
-- Instead: a GitHub Actions workflow inserts a row here (it already has
-- CORE_AUTOMATION_SUPABASE_URL/_API_KEY); conductor-server — which already has
-- real network access to openclaw-browser — polls this table in a
-- background loop, runs the requested agent turn in-process, and writes the
-- result back. No new secrets, no new network exposure.

CREATE TABLE IF NOT EXISTS public.ci_browser_jobs (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    -- 'discovery_agent' | 'spec_agent' | 'spec_coder_agent' — must match a
    -- key in adk_server.py's _build_cron_agent_registry().
    force_agent TEXT NOT NULL,
    prompt      TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'pending',  -- pending|running|completed|failed
    result_text TEXT,
    created_by  TEXT,                             -- github_actor, for observability
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS ci_browser_jobs_pending_idx
    ON public.ci_browser_jobs (created_at)
    WHERE status = 'pending';

-- ---------------------------------------------------------------------------
-- Row-Level Security
-- ---------------------------------------------------------------------------
-- Same trust boundary as cron_jobs: CORE_AUTOMATION_SUPABASE_API_KEY is a
-- service-role key (docs/supabase/CONFIGURATION.md), which bypasses RLS
-- entirely — so only a service_role policy is granted here. No anon policy:
-- unlike bughunt_batch_progress (which genuinely needs anon access from a
-- lower-privilege caller), nothing legitimate should ever touch this table
-- with anything less than the service-role key.

ALTER TABLE public.ci_browser_jobs ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS service_role_full_access ON public.ci_browser_jobs;
CREATE POLICY service_role_full_access ON public.ci_browser_jobs
    FOR ALL
    TO service_role
    USING (true)
    WITH CHECK (true);

GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.ci_browser_jobs TO service_role;

-- ---------------------------------------------------------------------------
-- ci_browser_jobs_claim_next: atomically claim the oldest pending job.
-- ---------------------------------------------------------------------------
-- FOR UPDATE SKIP LOCKED so multiple conductor-server replicas polling
-- concurrently never claim the same job twice.

CREATE OR REPLACE FUNCTION public.ci_browser_jobs_claim_next()
RETURNS public.ci_browser_jobs
LANGUAGE plpgsql
AS $$
DECLARE
    v_row public.ci_browser_jobs%ROWTYPE;
BEGIN
    SELECT * INTO v_row
    FROM public.ci_browser_jobs
    WHERE status = 'pending'
    ORDER BY created_at ASC
    LIMIT 1
    FOR UPDATE SKIP LOCKED;

    IF v_row.id IS NOT NULL THEN
        UPDATE public.ci_browser_jobs
        SET status = 'running', updated_at = now()
        WHERE id = v_row.id
        RETURNING * INTO v_row;
    END IF;

    RETURN v_row;
END;
$$;

GRANT EXECUTE ON FUNCTION public.ci_browser_jobs_claim_next() TO service_role;
