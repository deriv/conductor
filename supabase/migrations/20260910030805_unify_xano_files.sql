-- Generic Xano .xs source catalog.
-- One table for every configured Xano workspace repository, keyed by
-- (source_repo, file_name). Rows are written by the sync-xano-files Edge
-- Function for each repository listed in its XANO_SYNC_SOURCES config, and
-- read by agents through the search_xano_files RPC (filter_repo scopes a
-- search to one repository).

CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA extensions;

CREATE TABLE IF NOT EXISTS public.xano_files (
    source_repo   text      NOT NULL,
    file_name     text      NOT NULL,
    source_branch text,
    source_sha    text,
    raw_content   text      NOT NULL,
    ingested_at   timestamp with time zone NOT NULL DEFAULT now(),
    search_vector tsvector GENERATED ALWAYS AS (
        to_tsvector(
            'simple',
            coalesce(source_repo, '') || ' ' ||
            coalesce(file_name, '')   || ' ' ||
            coalesce(raw_content, '')
        )
    ) STORED,
    CONSTRAINT xano_files_pkey PRIMARY KEY (source_repo, file_name)
);

CREATE INDEX IF NOT EXISTS xano_files_source_sha_idx
    ON public.xano_files (source_repo, source_sha);

CREATE INDEX IF NOT EXISTS xano_files_search_vector_idx
    ON public.xano_files USING gin (search_vector);

CREATE INDEX IF NOT EXISTS xano_files_raw_content_trgm_idx
    ON public.xano_files USING gin (raw_content extensions.gin_trgm_ops);

CREATE OR REPLACE FUNCTION public.touch_xano_files_ingested_at()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    NEW.ingested_at = now();
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS touch_xano_files_ingested_at ON public.xano_files;

CREATE TRIGGER touch_xano_files_ingested_at
    BEFORE UPDATE ON public.xano_files
    FOR EACH ROW
    EXECUTE FUNCTION public.touch_xano_files_ingested_at();

CREATE OR REPLACE FUNCTION public.search_xano_files(
    search_query  text,
    filter_repo   text,
    result_limit  integer,
    result_offset integer
)
RETURNS TABLE (
    source_repo text,
    file_name   text,
    raw_content text,
    rank        real,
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
            xf.source_repo,
            xf.file_name,
            xf.raw_content,
            ts_rank_cd(xf.search_vector, qt.ts_query) AS rank
        FROM public.xano_files xf
        CROSS JOIN query_terms qt
        WHERE xf.search_vector @@ qt.ts_query
          AND (filter_repo IS NULL OR xf.source_repo = filter_repo)
    ),
    counted AS (
        SELECT count(*) AS total_count FROM matched
    )
    SELECT
        matched.source_repo,
        matched.file_name,
        matched.raw_content,
        matched.rank,
        counted.total_count
    FROM matched
    CROSS JOIN counted
    ORDER BY matched.rank DESC, matched.source_repo ASC, matched.file_name ASC
    LIMIT greatest(1, least(result_limit, 100))
    OFFSET greatest(0, result_offset);
$$;

ALTER TABLE public.xano_files ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS xano_files_select ON public.xano_files;
CREATE POLICY xano_files_select
    ON public.xano_files
    FOR SELECT
    USING (true);

GRANT SELECT ON public.xano_files TO anon, authenticated;
GRANT EXECUTE ON FUNCTION public.search_xano_files(text, text, integer, integer)
    TO anon, authenticated;
