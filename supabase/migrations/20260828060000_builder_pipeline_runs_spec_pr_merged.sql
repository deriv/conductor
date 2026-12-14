-- Track whether the OpenSpec PR has been merged before Spec-to-PR runs.
ALTER TABLE public.builder_pipeline_runs
    ADD COLUMN IF NOT EXISTS spec_pr_merged BOOLEAN NOT NULL DEFAULT false;
