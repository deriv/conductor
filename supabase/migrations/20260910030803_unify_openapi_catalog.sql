-- Generalize the OpenAPI catalog so multiple spec files can coexist.
-- PK becomes (source_file, http_method, path) because different specs can
-- share method+path pairs (e.g. POST /login). Pre-existing single-spec rows
-- (none on a fresh project) are attributed to a placeholder source_file.

ALTER TABLE IF EXISTS public.core_openapi_endpoints
    RENAME TO openapi_endpoints;

ALTER TABLE IF EXISTS public.core_openapi_sync_state
    RENAME TO openapi_sync_state;

ALTER TABLE public.openapi_endpoints
    ADD COLUMN IF NOT EXISTS source_file text;

UPDATE public.openapi_endpoints
SET source_file = 'openapi/openapi.json'
WHERE source_file IS NULL OR source_file = '';

ALTER TABLE public.openapi_endpoints
    ALTER COLUMN source_file SET NOT NULL;

ALTER TABLE public.openapi_endpoints
    DROP CONSTRAINT IF EXISTS core_openapi_endpoints_pkey;

ALTER TABLE public.openapi_endpoints
    ADD CONSTRAINT openapi_endpoints_pkey
    PRIMARY KEY (source_file, http_method, path);

ALTER TABLE public.openapi_endpoints
    RENAME CONSTRAINT core_openapi_endpoints_method_ok TO openapi_endpoints_method_ok;

ALTER INDEX IF EXISTS core_openapi_endpoints_path_idx
    RENAME TO openapi_endpoints_path_idx;

ALTER INDEX IF EXISTS core_openapi_endpoints_source_sha_idx
    RENAME TO openapi_endpoints_source_sha_idx;

CREATE INDEX IF NOT EXISTS openapi_endpoints_source_file_idx
    ON public.openapi_endpoints (source_file);

ALTER TABLE public.openapi_sync_state
    DROP CONSTRAINT IF EXISTS core_openapi_sync_state_singleton;

UPDATE public.openapi_sync_state
SET id = 'openapi/openapi.json'
WHERE id = 'core';

DROP TRIGGER IF EXISTS touch_core_openapi_endpoints_ingested_at
    ON public.openapi_endpoints;

CREATE OR REPLACE FUNCTION public.touch_openapi_endpoints_ingested_at()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    NEW.ingested_at = now();
    RETURN NEW;
END;
$$;

DROP FUNCTION IF EXISTS public.touch_core_openapi_endpoints_ingested_at();

CREATE TRIGGER touch_openapi_endpoints_ingested_at
    BEFORE UPDATE ON public.openapi_endpoints
    FOR EACH ROW
    EXECUTE FUNCTION public.touch_openapi_endpoints_ingested_at();

DROP POLICY IF EXISTS core_openapi_endpoints_select ON public.openapi_endpoints;
CREATE POLICY openapi_endpoints_select
    ON public.openapi_endpoints
    FOR SELECT
    USING (true);

DROP POLICY IF EXISTS core_openapi_sync_state_select ON public.openapi_sync_state;
CREATE POLICY openapi_sync_state_select
    ON public.openapi_sync_state
    FOR SELECT
    USING (true);

GRANT SELECT ON public.openapi_endpoints TO anon, authenticated;
GRANT SELECT ON public.openapi_sync_state TO anon, authenticated;
