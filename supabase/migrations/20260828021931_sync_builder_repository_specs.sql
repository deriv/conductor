-- Repository-backed OpenSpec inventory for builder dashboard metrics.
-- Active change proposals are not built; archived change proposals are implemented.

CREATE TABLE public.builder_repository_specs (
    repository      TEXT NOT NULL,
    spec_path       TEXT NOT NULL,
    status          TEXT NOT NULL CHECK (status IN ('not_built', 'implemented')),
    source_branch   TEXT NOT NULL,
    source_sha      TEXT NOT NULL,
    synced_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (repository, spec_path)
);

CREATE INDEX builder_repository_specs_repository_status_idx
    ON public.builder_repository_specs (repository, status);

ALTER TABLE public.builder_repository_specs ENABLE ROW LEVEL SECURITY;

CREATE POLICY service_role_full_access ON public.builder_repository_specs
    FOR ALL
    TO service_role
    USING (true)
    WITH CHECK (true);

GRANT SELECT, INSERT, UPDATE, DELETE
    ON TABLE public.builder_repository_specs
    TO service_role;

-- Schedule this job directly so it exists even before register_sync_cron_jobs()
-- is (re)run; that registrar also lists it, and both use the same job name.
DO $$
DECLARE
    existing_job_id bigint;
    has_required_secrets boolean;
BEGIN
    SELECT jobid INTO existing_job_id
    FROM cron.job
    WHERE jobname = 'sync-builder-repository-specs'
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
            'sync-builder-repository-specs',
            '*/5 * * * *',
            $cron$
            SELECT net.http_post(
                url := (
                    SELECT rtrim(btrim(decrypted_secret), '/')
                        || '/functions/v1/sync-builder-repository-specs'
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
        RAISE NOTICE 'Skipping builder spec sync cron: missing project_url and/or secret_key';
    END IF;
END
$$;
