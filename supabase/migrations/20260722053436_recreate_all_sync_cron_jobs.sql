-- Register all pg_cron sync jobs, reading credentials from Supabase Vault.
--
-- This is the single definition of public.register_sync_cron_jobs(). Each job
-- POSTs to one generic, config-driven Edge Function; which repositories each
-- function syncs is configured through that function's environment (e.g.
-- XANO_SYNC_SOURCES, BUSINESS_RULES_SYNC_SOURCES),
-- not here.
--
-- Required Vault secrets (Dashboard → Database → Vault, or SQL):
--
--   SELECT vault.create_secret('https://<project-ref>.supabase.co', 'project_url');
--   SELECT vault.create_secret('sb_secret_...', 'secret_key');  -- "cron" named key
--
-- Edge functions use auth: 'secret:cron', which validates the apikey header
-- against SUPABASE_SECRET_KEYS. New secret keys must NOT be sent as
-- Authorization: Bearer (platform rejects them as Invalid JWT).
--
-- Cron commands query vault.decrypted_secrets at runtime so the API key is
-- never stored in plaintext in cron.job.
--
-- To add jobs (for example a separate schedule per source, sending a POST body
-- such as {"source":"owner/repo"} to a multi-source function), extend v_jobs
-- below in a new migration that re-creates this function, then run
-- SELECT public.register_sync_cron_jobs();

CREATE EXTENSION IF NOT EXISTS pg_cron WITH SCHEMA extensions;
CREATE EXTENSION IF NOT EXISTS pg_net WITH SCHEMA extensions;
CREATE EXTENSION IF NOT EXISTS supabase_vault WITH SCHEMA vault;

-- ---------------------------------------------------------------------------
-- Registration function — reads project_url + secret_key from Vault
-- ---------------------------------------------------------------------------

CREATE OR REPLACE FUNCTION public.register_sync_cron_jobs()
RETURNS void
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
DECLARE
  existing_job_id      bigint;
  has_required_secrets boolean;

  -- Each row: job_name, cron_schedule, function_name, timeout_ms
  v_jobs text[][] := ARRAY[
    ARRAY['sync-business-rules',            '*/5 * * * *',  'sync-business-rules',            '5000'],
    ARRAY['sync-buildship-core-api',        '*/30 * * * *', 'sync-buildship-core-api',        '5000'],
    ARRAY['sync-buildship-workflows',       '*/30 * * * *', 'sync-buildship-workflows',       '5000'],
    ARRAY['sync-xano-files',                '*/30 * * * *', 'sync-xano-files',                '5000'],
    ARRAY['sync-m2m-auth',                  '*/30 * * * *', 'sync-m2m-auth',                  '5000'],
    ARRAY['sync-service-dependency-graph',  '*/30 * * * *', 'sync-service-dependency-graph',  '5000'],
    ARRAY['sync-core-openapi',              '*/5 * * * *',  'sync-core-openapi',              '5000'],
    ARRAY['sync-builder-repository-specs',  '*/5 * * * *',  'sync-builder-repository-specs',  '5000'],
    ARRAY['sync-builder-github-issues',     '*/5 * * * *',  'sync-builder-github-issues',     '5000']
  ];
  v_job text[];
BEGIN
  SELECT count(DISTINCT name) = 2
  INTO has_required_secrets
  FROM vault.decrypted_secrets
  WHERE name IN ('project_url', 'secret_key');

  IF NOT has_required_secrets THEN
    RAISE NOTICE 'Skipping cron registration: vault missing project_url and/or secret_key. '
                 'Run: SELECT vault.create_secret(''https://<project-ref>.supabase.co'', ''project_url''); '
                 'SELECT vault.create_secret(''sb_secret_...'', ''secret_key''); '
                 'then call SELECT public.register_sync_cron_jobs();';
    RETURN;
  END IF;

  FOREACH v_job SLICE 1 IN ARRAY v_jobs LOOP
    SELECT jobid INTO existing_job_id
    FROM cron.job WHERE jobname = v_job[1] LIMIT 1;

    IF existing_job_id IS NOT NULL THEN
      PERFORM cron.unschedule(existing_job_id);
    END IF;

    -- Vault lookups run at job execution time (key never stored in cron.job).
    PERFORM cron.schedule(
      v_job[1],
      v_job[2],
      format(
        $sql$
        SELECT net.http_post(
          url := (
            SELECT rtrim(btrim(decrypted_secret), '/') || %L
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
            )
          ),
          body := '{}'::jsonb,
          timeout_milliseconds := %s
        ) AS request_id;
        $sql$,
        '/functions/v1/' || v_job[3],
        v_job[4]::integer
      )
    );

    RAISE NOTICE '% cron job registered successfully', v_job[1];
  END LOOP;
END;
$$;

REVOKE ALL ON FUNCTION public.register_sync_cron_jobs() FROM PUBLIC, anon, authenticated;

-- ---------------------------------------------------------------------------
-- Register jobs immediately (no-op when Vault secrets are missing)
-- ---------------------------------------------------------------------------

SELECT public.register_sync_cron_jobs();
