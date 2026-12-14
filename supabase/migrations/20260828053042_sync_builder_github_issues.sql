-- GitHub issues filed by verifier / quality-check, synced for builder metrics.
-- Identified by labels qa:verifier and qa:quality-check.

CREATE TABLE public.builder_github_issues (
    repository      TEXT NOT NULL,
    org             TEXT NOT NULL,
    issue_number    INTEGER NOT NULL CHECK (issue_number > 0),
    html_url        TEXT NOT NULL,
    title           TEXT NOT NULL DEFAULT '',
    state           TEXT NOT NULL CHECK (state IN ('open', 'closed')),
    source          TEXT NOT NULL CHECK (source IN ('verifier', 'quality_check')),
    labels          TEXT[] NOT NULL DEFAULT '{}',
    github_created_at TIMESTAMPTZ,
    synced_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (repository, issue_number)
);

CREATE INDEX builder_github_issues_repository_source_idx
    ON public.builder_github_issues (repository, source);

CREATE INDEX builder_github_issues_org_synced_at_idx
    ON public.builder_github_issues (org, synced_at);

ALTER TABLE public.builder_github_issues ENABLE ROW LEVEL SECURITY;

CREATE POLICY service_role_full_access ON public.builder_github_issues
    FOR ALL
    TO service_role
    USING (true)
    WITH CHECK (true);

GRANT SELECT, INSERT, UPDATE, DELETE
    ON TABLE public.builder_github_issues
    TO service_role;

DO $$
DECLARE
    existing_job_id bigint;
    has_required_secrets boolean;
BEGIN
    SELECT jobid INTO existing_job_id
    FROM cron.job
    WHERE jobname = 'sync-builder-github-issues'
    LIMIT 1;

    IF existing_job_id IS NOT NULL THEN
        PERFORM cron.unschedule(existing_job_id);
    END IF;

    SELECT count(DISTINCT name) = 2
    INTO has_required_secrets
    FROM vault.decrypted_secrets
    WHERE name IN ('project_url', 'secret_key');

    IF has_required_secrets THEN
        PERFORM cron.schedule(
            'sync-builder-github-issues',
            '*/5 * * * *',
            $cron$
            SELECT net.http_post(
                url := (
                    SELECT rtrim(btrim(decrypted_secret), '/')
                        || '/functions/v1/sync-builder-github-issues'
                    FROM vault.decrypted_secrets
                    WHERE name = 'project_url'
                    LIMIT 1
                ),
                headers := jsonb_build_object(
                    'Content-Type', 'application/json',
                    'apikey', (
                        SELECT btrim(decrypted_secret)
                        FROM vault.decrypted_secrets
                        WHERE name = 'secret_key'
                        LIMIT 1
                    ),
                    'Authorization', 'Bearer ' || (
                        SELECT btrim(decrypted_secret)
                        FROM vault.decrypted_secrets
                        WHERE name = 'secret_key'
                        LIMIT 1
                    )
                ),
                body := '{}'::jsonb,
                timeout_milliseconds := 5000
            );
            $cron$
        );
    ELSE
        RAISE NOTICE 'Skipping builder GitHub issue sync cron: missing project_url and/or secret_key';
    END IF;
END
$$;
