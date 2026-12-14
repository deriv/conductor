-- Incident Knowledge Base — centralised index for BuildShip workflow files.
-- Stores per-file rows from your repos for use by the
-- Incident Investigation Agent's specialist sub-agents.
-- Discriminated by `domain` so one table can serve several analysts (one
-- domain per configured source) as they are onboarded.

CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA extensions;

CREATE TABLE IF NOT EXISTS public.buildship_core_api_files (
    domain          text        NOT NULL,
    branch          text        NOT NULL,
    file_path       text        NOT NULL,
    file_name       text        NOT NULL,
    workflow_name   text,
    source_repo     text,
    source_sha      text,
    content         text        NOT NULL,
    ingested_at     timestamptz NOT NULL DEFAULT now(),
    search_vector   tsvector    GENERATED ALWAYS AS (
        to_tsvector(
            'simple',
            coalesce(workflow_name, '') || ' ' ||
            coalesce(file_path,     '') || ' ' ||
            coalesce(content,       '')
        )
    ) STORED,
    CONSTRAINT buildship_core_api_files_pkey PRIMARY KEY (domain, branch, file_path)
);

CREATE INDEX IF NOT EXISTS buildship_core_api_files_domain_branch_idx
    ON public.buildship_core_api_files (domain, branch);

CREATE INDEX IF NOT EXISTS buildship_core_api_files_workflow_name_idx
    ON public.buildship_core_api_files (domain, branch, workflow_name);

CREATE INDEX IF NOT EXISTS buildship_core_api_files_source_sha_idx
    ON public.buildship_core_api_files (domain, branch, source_sha);

CREATE INDEX IF NOT EXISTS buildship_core_api_files_search_vector_idx
    ON public.buildship_core_api_files USING gin (search_vector);

CREATE INDEX IF NOT EXISTS buildship_core_api_files_content_trgm_idx
    ON public.buildship_core_api_files USING gin (content extensions.gin_trgm_ops);

-- Keep ingested_at current on every update.
CREATE OR REPLACE FUNCTION public.touch_buildship_core_api_files_ingested_at()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    NEW.ingested_at = now();
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS touch_buildship_core_api_files_ingested_at
    ON public.buildship_core_api_files;

CREATE TRIGGER touch_buildship_core_api_files_ingested_at
    BEFORE UPDATE ON public.buildship_core_api_files
    FOR EACH ROW
    EXECUTE FUNCTION public.touch_buildship_core_api_files_ingested_at();

-- Full-text search RPC — mirrors search_buildship_workflow_files in shape.
CREATE OR REPLACE FUNCTION public.search_buildship_core_api_files(
    search_domain   text,
    search_branch   text,
    search_query    text,
    result_limit    integer DEFAULT 10,
    result_offset   integer DEFAULT 0
)
RETURNS TABLE (
    file_path       text,
    file_name       text,
    workflow_name   text,
    content         text,
    rank            real,
    total_count     bigint
)
LANGUAGE sql
STABLE
AS $$
    WITH sanitized AS (
        SELECT NULLIF(trim(search_query), '') AS query_text
    ),
    query_terms AS (
        SELECT websearch_to_tsquery('simple', query_text) AS ts_query
        FROM sanitized
        WHERE query_text IS NOT NULL
    ),
    matched AS (
        SELECT
            ikf.file_path,
            ikf.file_name,
            ikf.workflow_name,
            ikf.content,
            ts_rank_cd(ikf.search_vector, qt.ts_query) AS rank
        FROM public.buildship_core_api_files ikf
        CROSS JOIN query_terms qt
        WHERE ikf.domain = search_domain
          AND ikf.branch = search_branch
          AND ikf.search_vector @@ qt.ts_query
    ),
    counted AS (
        SELECT count(*) AS total_count FROM matched
    )
    SELECT
        matched.file_path,
        matched.file_name,
        matched.workflow_name,
        matched.content,
        matched.rank,
        counted.total_count
    FROM matched
    CROSS JOIN counted
    ORDER BY matched.rank DESC, matched.workflow_name ASC, matched.file_path ASC
    LIMIT  greatest(1, least(result_limit, 100))
    OFFSET greatest(0, result_offset);
$$;

ALTER TABLE public.buildship_core_api_files ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS buildship_core_api_files_select
    ON public.buildship_core_api_files;

CREATE POLICY buildship_core_api_files_select
    ON public.buildship_core_api_files
    FOR SELECT
    USING (true);

-- Write policies are intentionally omitted for anon/authenticated roles.
-- The sync Edge Function uses a service-role key that bypasses RLS.

GRANT SELECT ON public.buildship_core_api_files TO anon, authenticated;
GRANT EXECUTE ON FUNCTION public.search_buildship_core_api_files(text, text, text, integer, integer)
    TO anon, authenticated;
