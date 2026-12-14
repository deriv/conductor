-- Builder pipeline monitoring — one pipeline per source issue + stage attempts.
-- Written by hub workflows (and quality-automation companion) via service-role
-- PostgREST. Read by the dashboard via service-role only.

CREATE TABLE IF NOT EXISTS public.builder_pipeline_runs (
    id                      UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    pipeline_run_id         TEXT NOT NULL UNIQUE,
    repository              TEXT NOT NULL,
    source_issue_number     INTEGER NOT NULL,
    source_issue_url        TEXT,
    overall_status          TEXT NOT NULL DEFAULT 'queued'
        CHECK (overall_status IN (
            'queued', 'in_progress', 'waiting_for_merge', 'completed',
            'failed', 'skipped', 'cancelled', 'unknown', 'dispatched'
        )),
    spec_pr_url             TEXT,
    implementation_pr_url   TEXT,
    openspec_change         TEXT,
    created_by              TEXT,
    created_at              TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT builder_pipeline_runs_repo_issue_unique
        UNIQUE (repository, source_issue_number)
);

CREATE INDEX IF NOT EXISTS builder_pipeline_runs_updated_idx
    ON public.builder_pipeline_runs (updated_at DESC);

CREATE INDEX IF NOT EXISTS builder_pipeline_runs_status_idx
    ON public.builder_pipeline_runs (overall_status)
    WHERE overall_status IN ('queued', 'in_progress', 'waiting_for_merge', 'dispatched');

CREATE INDEX IF NOT EXISTS builder_pipeline_runs_repository_idx
    ON public.builder_pipeline_runs (repository);

CREATE TABLE IF NOT EXISTS public.builder_workflow_runs (
    id                      UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    pipeline_run_id         TEXT NOT NULL
        REFERENCES public.builder_pipeline_runs (pipeline_run_id) ON DELETE CASCADE,
    stage                   TEXT NOT NULL
        CHECK (stage IN (
            'issue_to_spec', 'spec_to_pr', 'verifier', 'quality_check'
        )),
    status                  TEXT NOT NULL DEFAULT 'queued'
        CHECK (status IN (
            'queued', 'in_progress', 'waiting_for_merge', 'completed',
            'failed', 'skipped', 'cancelled', 'unknown', 'dispatched'
        )),
    attempt                 INTEGER NOT NULL DEFAULT 1 CHECK (attempt >= 1),
    workflow_id             TEXT,
    github_run_id           TEXT,
    github_run_url          TEXT,
    started_at              TIMESTAMPTZ,
    finished_at             TIMESTAMPTZ,
    duration_ms             INTEGER,
    error_summary           TEXT,
    artifact_urls           JSONB NOT NULL DEFAULT '[]'::jsonb,
    dispatch_inputs         JSONB NOT NULL DEFAULT '{}'::jsonb,
    event_id                TEXT,
    created_at              TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT builder_workflow_runs_stage_attempt_unique
        UNIQUE (pipeline_run_id, stage, attempt),
    CONSTRAINT builder_workflow_runs_event_id_unique
        UNIQUE (event_id)
);

CREATE INDEX IF NOT EXISTS builder_workflow_runs_pipeline_idx
    ON public.builder_workflow_runs (pipeline_run_id, stage, attempt DESC);

CREATE INDEX IF NOT EXISTS builder_workflow_runs_active_idx
    ON public.builder_workflow_runs (status)
    WHERE status IN ('queued', 'in_progress', 'waiting_for_merge', 'dispatched');

ALTER TABLE public.builder_pipeline_runs ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.builder_workflow_runs ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS service_role_full_access ON public.builder_pipeline_runs;
CREATE POLICY service_role_full_access ON public.builder_pipeline_runs
    FOR ALL
    TO service_role
    USING (true)
    WITH CHECK (true);

DROP POLICY IF EXISTS service_role_full_access ON public.builder_workflow_runs;
CREATE POLICY service_role_full_access ON public.builder_workflow_runs
    FOR ALL
    TO service_role
    USING (true)
    WITH CHECK (true);

GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.builder_pipeline_runs TO service_role;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.builder_workflow_runs TO service_role;
