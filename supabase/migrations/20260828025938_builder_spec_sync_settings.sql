-- Singleton row. Change max_repos_per_tick here; the next cron tick picks it up.
-- Empty allowed_orgs means every org the GitHub App is installed on.

CREATE TABLE public.builder_repository_spec_sync_settings (
    id                  SMALLINT PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    max_repos_per_tick  INTEGER NOT NULL DEFAULT 100
        CHECK (max_repos_per_tick BETWEEN 1 AND 500),
    allowed_orgs        TEXT[] NOT NULL DEFAULT '{}'
);

INSERT INTO public.builder_repository_spec_sync_settings (id)
VALUES (1);

ALTER TABLE public.builder_repository_spec_sync_settings ENABLE ROW LEVEL SECURITY;

CREATE POLICY service_role_full_access ON public.builder_repository_spec_sync_settings
    FOR ALL
    TO service_role
    USING (true)
    WITH CHECK (true);

GRANT SELECT, INSERT, UPDATE, DELETE
    ON TABLE public.builder_repository_spec_sync_settings
    TO service_role;
