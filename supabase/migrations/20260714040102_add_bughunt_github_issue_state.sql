-- Track live GitHub issue state for bughunt tasks without overwriting the
-- agent's original status classification.

ALTER TABLE public.bughunt_tasks
    ADD COLUMN IF NOT EXISTS github_state TEXT CHECK (github_state IS NULL OR github_state IN ('open', 'closed')),
    ADD COLUMN IF NOT EXISTS github_state_reason TEXT CHECK (github_state_reason IS NULL OR github_state_reason IN ('completed', 'not_planned')),
    ADD COLUMN IF NOT EXISTS github_closed_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS github_synced_at TIMESTAMPTZ;

CREATE INDEX IF NOT EXISTS idx_bughunt_tasks_github_repository_issue_number
    ON public.bughunt_tasks (github_repository, github_issue_number)
    WHERE github_repository IS NOT NULL
      AND github_issue_number IS NOT NULL;

COMMENT ON COLUMN public.bughunt_tasks.github_state IS
    'Latest GitHub issue state synced from issues webhooks; preserves the agent status column.';
COMMENT ON COLUMN public.bughunt_tasks.github_state_reason IS
    'Latest GitHub issue state_reason (for example completed or not_planned) synced from issues webhooks.';
COMMENT ON COLUMN public.bughunt_tasks.github_closed_at IS
    'GitHub issue closed_at timestamp from the latest synced closed payload.';
COMMENT ON COLUMN public.bughunt_tasks.github_synced_at IS
    'Timestamp when GitHub issue state was last synced into bughunt_tasks.';
