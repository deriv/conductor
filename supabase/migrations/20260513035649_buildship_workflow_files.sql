-- Centralized BuildShip workflow read-only index.
-- This table lets API Builder read-only agents query pre-built workflow data
-- from Supabase instead of rebuilding local SQLite databases on startup.

CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA extensions;

CREATE TABLE IF NOT EXISTS public.buildship_workflow_files (
    branch text NOT NULL,
    file_name text NOT NULL,
    workflow_name text,
    workflow_id text,
    source_repo text,
    source_branch text,
    source_sha text,
    optimized_content text NOT NULL,
    nodes jsonb NOT NULL DEFAULT '[]'::jsonb,
    ingested_at timestamp with time zone NOT NULL DEFAULT now(),
    search_vector tsvector GENERATED ALWAYS AS (
        to_tsvector(
            'simple',
            coalesce(file_name, '') || ' ' ||
            coalesce(workflow_name, '') || ' ' ||
            coalesce(optimized_content, '')
        )
    ) STORED,
    CONSTRAINT buildship_workflow_files_pkey PRIMARY KEY (branch, file_name)
);

CREATE INDEX IF NOT EXISTS buildship_workflow_files_branch_name_idx
    ON public.buildship_workflow_files (branch, workflow_name);

CREATE INDEX IF NOT EXISTS buildship_workflow_files_source_sha_idx
    ON public.buildship_workflow_files (branch, source_sha);

CREATE INDEX IF NOT EXISTS buildship_workflow_files_search_vector_idx
    ON public.buildship_workflow_files USING gin (search_vector);

CREATE INDEX IF NOT EXISTS buildship_workflow_files_content_trgm_idx
    ON public.buildship_workflow_files USING gin (optimized_content extensions.gin_trgm_ops);

CREATE OR REPLACE FUNCTION public.touch_buildship_workflow_files_ingested_at()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    NEW.ingested_at = now();
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS touch_buildship_workflow_files_ingested_at
    ON public.buildship_workflow_files;

CREATE TRIGGER touch_buildship_workflow_files_ingested_at
    BEFORE UPDATE ON public.buildship_workflow_files
    FOR EACH ROW
    EXECUTE FUNCTION public.touch_buildship_workflow_files_ingested_at();

CREATE OR REPLACE FUNCTION public.search_buildship_workflow_files(
    search_branch text,
    search_query text,
    result_limit integer DEFAULT 10,
    result_offset integer DEFAULT 0
)
RETURNS TABLE (
    file_name text,
    workflow_name text,
    workflow_id text,
    optimized_content text,
    rank real,
    total_count bigint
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
            bwf.file_name,
            bwf.workflow_name,
            bwf.workflow_id,
            bwf.optimized_content,
            ts_rank_cd(bwf.search_vector, qt.ts_query) AS rank
        FROM public.buildship_workflow_files bwf
        CROSS JOIN query_terms qt
        WHERE bwf.branch = search_branch
          AND bwf.search_vector @@ qt.ts_query
    ),
    counted AS (
        SELECT count(*) AS total_count FROM matched
    )
    SELECT
        matched.file_name,
        matched.workflow_name,
        matched.workflow_id,
        matched.optimized_content,
        matched.rank,
        counted.total_count
    FROM matched
    CROSS JOIN counted
    ORDER BY matched.rank DESC, matched.workflow_name ASC, matched.file_name ASC
    LIMIT greatest(1, least(result_limit, 100))
    OFFSET greatest(0, result_offset);
$$;

ALTER TABLE public.buildship_workflow_files ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS buildship_workflow_files_select
    ON public.buildship_workflow_files;

CREATE POLICY buildship_workflow_files_select
    ON public.buildship_workflow_files
    FOR SELECT
    USING (true);

-- The sync job should use a service-role key, which bypasses RLS. Write
-- policies are intentionally omitted for anon/authenticated roles to keep the
-- API Builder read-only agent read-only at the database layer.

GRANT SELECT ON public.buildship_workflow_files TO anon, authenticated;
GRANT EXECUTE ON FUNCTION public.search_buildship_workflow_files(text, text, integer, integer)
    TO anon, authenticated;
