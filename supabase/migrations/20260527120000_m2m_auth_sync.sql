-- M2M auth knowledge-base read-only index.
-- Indexes source files (Lambda handlers, scripts, CloudFormation templates,
-- and documentation) from your M2M auth service repository.
--
-- Files are populated by the sync-m2m-auth Edge Function (scheduled by
-- register_sync_cron_jobs()). Agents query this table via m2m_auth_kb_tools
-- to understand the scope validator logic, client configurations, and
-- resource server definitions during incident investigations.

CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA extensions;

-- ---------------------------------------------------------------------------
-- Table
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS public.m2m_auth_files (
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
    CONSTRAINT m2m_auth_files_pkey PRIMARY KEY (source_repo, file_name)
);

CREATE INDEX IF NOT EXISTS m2m_auth_files_source_sha_idx
    ON public.m2m_auth_files (source_repo, source_sha);

CREATE INDEX IF NOT EXISTS m2m_auth_files_search_vector_idx
    ON public.m2m_auth_files USING gin (search_vector);

-- Trigram index supports fast ILIKE substring lookups (scope name / function search).
CREATE INDEX IF NOT EXISTS m2m_auth_files_raw_content_trgm_idx
    ON public.m2m_auth_files USING gin (raw_content extensions.gin_trgm_ops);

-- ---------------------------------------------------------------------------
-- Trigger: refresh ingested_at on update
-- ---------------------------------------------------------------------------

CREATE OR REPLACE FUNCTION public.touch_m2m_auth_files_ingested_at()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    NEW.ingested_at = now();
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS touch_m2m_auth_files_ingested_at
    ON public.m2m_auth_files;

CREATE TRIGGER touch_m2m_auth_files_ingested_at
    BEFORE UPDATE ON public.m2m_auth_files
    FOR EACH ROW
    EXECUTE FUNCTION public.touch_m2m_auth_files_ingested_at();

-- ---------------------------------------------------------------------------
-- Search helper function
-- ---------------------------------------------------------------------------

CREATE OR REPLACE FUNCTION public.search_m2m_auth_files(
    search_query  text,
    result_limit  integer DEFAULT 10,
    result_offset integer DEFAULT 0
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
            maf.source_repo,
            maf.file_name,
            maf.raw_content,
            ts_rank_cd(maf.search_vector, qt.ts_query) AS rank
        FROM public.m2m_auth_files maf
        CROSS JOIN query_terms qt
        WHERE maf.search_vector @@ qt.ts_query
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
    ORDER BY matched.rank DESC, matched.file_name ASC
    LIMIT greatest(1, least(result_limit, 100))
    OFFSET greatest(0, result_offset);
$$;

-- ---------------------------------------------------------------------------
-- Row Level Security
-- ---------------------------------------------------------------------------

ALTER TABLE public.m2m_auth_files ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS m2m_auth_files_select ON public.m2m_auth_files;
CREATE POLICY m2m_auth_files_select
    ON public.m2m_auth_files
    FOR SELECT
    USING (true);

-- The sync job uses a service-role key (bypasses RLS). Write policies are
-- intentionally omitted for anon/authenticated roles so read-only agents
-- cannot modify indexed source files.

GRANT SELECT ON public.m2m_auth_files TO anon, authenticated;
GRANT EXECUTE ON FUNCTION public.search_m2m_auth_files(text, integer, integer)
    TO anon, authenticated;
