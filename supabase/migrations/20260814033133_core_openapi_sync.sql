-- OpenAPI endpoint catalog for spec_agent / spec_coder_agent.
-- One row per HTTP endpoint from the OpenAPI spec file(s) configured for the
-- sync-core-openapi Edge Function (scheduled by register_sync_cron_jobs()).

CREATE TABLE IF NOT EXISTS public.core_openapi_endpoints (
    http_method      text        NOT NULL,
    path             text        NOT NULL,
    summary          text        NOT NULL DEFAULT '',
    description      text        NOT NULL DEFAULT '',
    operation_id     text        NOT NULL DEFAULT '',
    tags             text[]      NOT NULL DEFAULT '{}',
    deprecated       boolean     NOT NULL DEFAULT false,
    operation        jsonb       NOT NULL,
    path_parameters  jsonb,
    source_sha       text        NOT NULL,
    ingested_at      timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT core_openapi_endpoints_pkey PRIMARY KEY (http_method, path),
    CONSTRAINT core_openapi_endpoints_method_ok CHECK (
        http_method = ANY (ARRAY[
            'GET', 'PUT', 'POST', 'DELETE', 'OPTIONS', 'HEAD', 'PATCH', 'TRACE'
        ])
    )
);

CREATE INDEX IF NOT EXISTS core_openapi_endpoints_path_idx
    ON public.core_openapi_endpoints (path);

CREATE INDEX IF NOT EXISTS core_openapi_endpoints_source_sha_idx
    ON public.core_openapi_endpoints (source_sha);

CREATE TABLE IF NOT EXISTS public.core_openapi_sync_state (
    id               text        PRIMARY KEY DEFAULT 'core',
    source_url       text        NOT NULL,
    title            text        NOT NULL DEFAULT '',
    openapi          text        NOT NULL DEFAULT '',
    source_sha       text,
    operation_count  integer     NOT NULL DEFAULT 0,
    ingested_at      timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT core_openapi_sync_state_singleton CHECK (id = 'core')
);

CREATE OR REPLACE FUNCTION public.touch_core_openapi_endpoints_ingested_at()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    NEW.ingested_at = now();
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS touch_core_openapi_endpoints_ingested_at
    ON public.core_openapi_endpoints;

CREATE TRIGGER touch_core_openapi_endpoints_ingested_at
    BEFORE UPDATE ON public.core_openapi_endpoints
    FOR EACH ROW
    EXECUTE FUNCTION public.touch_core_openapi_endpoints_ingested_at();

ALTER TABLE public.core_openapi_endpoints ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.core_openapi_sync_state ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS core_openapi_endpoints_select
    ON public.core_openapi_endpoints;

CREATE POLICY core_openapi_endpoints_select
    ON public.core_openapi_endpoints
    FOR SELECT
    USING (true);

DROP POLICY IF EXISTS core_openapi_sync_state_select
    ON public.core_openapi_sync_state;

CREATE POLICY core_openapi_sync_state_select
    ON public.core_openapi_sync_state
    FOR SELECT
    USING (true);

-- Write policies are intentionally omitted for anon/authenticated roles.
-- The sync Edge Function uses a service-role key that bypasses RLS.

GRANT SELECT ON public.core_openapi_endpoints TO anon, authenticated;
GRANT SELECT ON public.core_openapi_sync_state TO anon, authenticated;
