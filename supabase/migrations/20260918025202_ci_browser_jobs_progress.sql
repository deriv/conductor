-- Live agent thinking for the Builder dashboard. Separate from dashboard JSON
-- so a progress write cannot wipe pipeline_run_id / stage on the envelope.

ALTER TABLE public.ci_browser_jobs
    ADD COLUMN IF NOT EXISTS progress JSONB;
