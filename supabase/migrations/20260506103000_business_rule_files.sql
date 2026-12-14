-- Centralized business-rules read-only index.
-- This table lets read-only agents query pre-built GoRules data from Supabase
-- instead of rebuilding local SQLite databases on startup.

CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA extensions;

CREATE TABLE IF NOT EXISTS public.business_rule_files (
    scope text NOT NULL,
    file_name text NOT NULL,
    project_id text,
    source_repo text,
    source_branch text,
    source_sha text,
    optimized_content text NOT NULL,
    nodes jsonb NOT NULL DEFAULT '[]'::jsonb,
    ingested_at timestamp with time zone NOT NULL DEFAULT now(),
    search_vector tsvector GENERATED ALWAYS AS (
        to_tsvector('simple', coalesce(file_name, '') || ' ' || coalesce(optimized_content, ''))
    ) STORED,
    CONSTRAINT business_rule_files_pkey PRIMARY KEY (scope, file_name)
);

CREATE INDEX IF NOT EXISTS business_rule_files_scope_file_name_idx
    ON public.business_rule_files (scope, file_name);

CREATE INDEX IF NOT EXISTS business_rule_files_project_scope_idx
    ON public.business_rule_files (project_id, scope);

CREATE INDEX IF NOT EXISTS business_rule_files_source_sha_idx
    ON public.business_rule_files (scope, source_sha);

CREATE INDEX IF NOT EXISTS business_rule_files_search_vector_idx
    ON public.business_rule_files USING gin (search_vector);

CREATE INDEX IF NOT EXISTS business_rule_files_optimized_content_trgm_idx
    ON public.business_rule_files USING gin (optimized_content extensions.gin_trgm_ops);

CREATE OR REPLACE FUNCTION public.touch_business_rule_files_ingested_at()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    NEW.ingested_at = now();
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS touch_business_rule_files_ingested_at
    ON public.business_rule_files;

CREATE TRIGGER touch_business_rule_files_ingested_at
    BEFORE UPDATE ON public.business_rule_files
    FOR EACH ROW
    EXECUTE FUNCTION public.touch_business_rule_files_ingested_at();

CREATE OR REPLACE FUNCTION public.search_business_rule_files(
    search_scope text,
    search_query text,
    result_limit integer DEFAULT 10,
    result_offset integer DEFAULT 0
)
RETURNS TABLE (
    file_name text,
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
            brf.file_name,
            brf.optimized_content,
            ts_rank_cd(brf.search_vector, qt.ts_query) AS rank
        FROM public.business_rule_files brf
        CROSS JOIN query_terms qt
        WHERE brf.scope = search_scope
          AND brf.search_vector @@ qt.ts_query
    ),
    counted AS (
        SELECT count(*) AS total_count FROM matched
    )
    SELECT
        matched.file_name,
        matched.optimized_content,
        matched.rank,
        counted.total_count
    FROM matched
    CROSS JOIN counted
    ORDER BY matched.rank DESC, matched.file_name ASC
    LIMIT greatest(1, least(result_limit, 100))
    OFFSET greatest(0, result_offset);
$$;

ALTER TABLE public.business_rule_files ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS business_rule_files_select ON public.business_rule_files;
CREATE POLICY business_rule_files_select
    ON public.business_rule_files
    FOR SELECT
    USING (true);

-- The ingestion script should normally use a service-role key, which bypasses
-- RLS. These write policies are intentionally omitted for anon/authenticated
-- roles to keep the read-only agent read-only at the database layer.

GRANT SELECT ON public.business_rule_files TO anon, authenticated;
GRANT EXECUTE ON FUNCTION public.search_business_rule_files(text, text, integer, integer)
    TO anon, authenticated;
