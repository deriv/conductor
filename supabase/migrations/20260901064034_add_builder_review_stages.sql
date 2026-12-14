ALTER TABLE public.builder_workflow_runs
    DROP CONSTRAINT IF EXISTS builder_workflow_runs_stage_check;

ALTER TABLE public.builder_workflow_runs
    ADD CONSTRAINT builder_workflow_runs_stage_check
    CHECK (stage IN (
        'issue_to_spec',
        'spec_to_pr',
        'code_review',
        'security_review',
        'verifier',
        'quality_check'
    ));
