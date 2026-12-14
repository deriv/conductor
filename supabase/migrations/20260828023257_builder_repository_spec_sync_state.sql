-- One row per repository so idle cron ticks can skip the GitHub tree fetch
-- when HEAD has not moved. Empty OpenSpec repos still need this SHA.

CREATE TABLE public.builder_repository_spec_sync_state (
    repository      TEXT PRIMARY KEY,
    source_branch   TEXT NOT NULL,
    source_sha      TEXT NOT NULL,
    last_synced_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

ALTER TABLE public.builder_repository_spec_sync_state ENABLE ROW LEVEL SECURITY;

CREATE POLICY service_role_full_access ON public.builder_repository_spec_sync_state
    FOR ALL
    TO service_role
    USING (true)
    WITH CHECK (true);

GRANT SELECT, INSERT, UPDATE, DELETE
    ON TABLE public.builder_repository_spec_sync_state
    TO service_role;
