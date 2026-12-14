-- Quality checks can run without an SDLC pipeline (explore / no source issue).
ALTER TABLE public.builder_workflow_runs
    ALTER COLUMN pipeline_run_id DROP NOT NULL;

CREATE INDEX IF NOT EXISTS builder_workflow_runs_quality_check_started_idx
    ON public.builder_workflow_runs (started_at DESC NULLS LAST)
    WHERE stage = 'quality_check';
