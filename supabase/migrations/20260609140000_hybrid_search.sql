-- Migration: Hybrid FTS + semantic search (RRF) for ADK memory and Core Brain
-- Requires: 20260609120000 (storage_memories), 20260609130000 (search_text, embedding), 20260506092515 (core_brain)
-- Deploy with app code in the same release.

-- ---------------------------------------------------------------------------
-- ADK memory: full-text search vector on storage_memories.search_text
-- ---------------------------------------------------------------------------

ALTER TABLE storage_memories ADD COLUMN IF NOT EXISTS search_vector tsvector
    GENERATED ALWAYS AS (to_tsvector('english', coalesce(search_text, ''))) STORED;

CREATE INDEX IF NOT EXISTS idx_storage_memories_search_vector
    ON storage_memories USING gin (search_vector);

-- ---------------------------------------------------------------------------
-- Core Brain: full-text search vector on message text
-- ---------------------------------------------------------------------------

ALTER TABLE core_brain_slack_messages ADD COLUMN IF NOT EXISTS search_vector tsvector
    GENERATED ALWAYS AS (to_tsvector('english', coalesce(text, ''))) STORED;

CREATE INDEX IF NOT EXISTS idx_core_brain_slack_messages_search_vector
    ON core_brain_slack_messages USING gin (search_vector);

-- Partial sender_name filter (ILIKE '%..%') in hybrid/FTS RPCs
CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA extensions;

CREATE INDEX IF NOT EXISTS idx_core_brain_slack_messages_sender_name_trgm
    ON public.core_brain_slack_messages USING gin (sender_name extensions.gin_trgm_ops);

-- ---------------------------------------------------------------------------
-- Hybrid RPC: ADK long-term memory (scoped via storage_messages join)
-- ---------------------------------------------------------------------------

CREATE OR REPLACE FUNCTION hybrid_match_storage_memories(
    query_text        text,
    query_embedding   vector(1536),
    match_count       int,
    filter_app_name   text,
    filter_user_email text,
    match_threshold   float,
    rrf_k             int,
    fts_weight        float,
    semantic_weight   float
)
RETURNS TABLE (
    message_id    uuid,
    message_data  jsonb,
    msg_timestamp timestamptz,
    fts_rank      float,
    similarity    float,
    hybrid_score  float
)
LANGUAGE sql STABLE
SET search_path = ''
AS $$
    WITH full_text AS (
        SELECT
            mem.message_id,
            ROW_NUMBER() OVER (
                ORDER BY ts_rank_cd(mem.search_vector, websearch_to_tsquery('english', query_text)) DESC
            ) AS rank_ix
        FROM public.storage_memories mem
        JOIN public.storage_messages m ON m.id = mem.message_id
        WHERE query_text IS NOT NULL
          AND trim(query_text) <> ''
          AND mem.search_vector @@ websearch_to_tsquery('english', query_text)
          AND m.app_name = filter_app_name
          AND m.user_email = filter_user_email
        LIMIT LEAST(match_count, 30) * 2
    ),
    semantic AS (
        SELECT
            mem.message_id,
            ROW_NUMBER() OVER (ORDER BY public.cosine_distance(mem.embedding, query_embedding)) AS rank_ix,
            (1 - public.cosine_distance(mem.embedding, query_embedding))::float AS similarity
        FROM public.storage_memories mem
        JOIN public.storage_messages m ON m.id = mem.message_id
        WHERE mem.embedding IS NOT NULL
          AND m.app_name = filter_app_name
          AND m.user_email = filter_user_email
          AND (1 - public.cosine_distance(mem.embedding, query_embedding)) > match_threshold
        LIMIT LEAST(match_count, 30) * 2
    ),
    merged AS (
        SELECT
            COALESCE(ft.message_id, sem.message_id) AS message_id,
            COALESCE(1.0 / (rrf_k + ft.rank_ix), 0.0) * fts_weight
                + COALESCE(1.0 / (rrf_k + sem.rank_ix), 0.0) * semantic_weight AS hybrid_score,
            CASE WHEN ft.rank_ix IS NOT NULL
                THEN ts_rank_cd(
                    (SELECT mem2.search_vector FROM public.storage_memories mem2 WHERE mem2.message_id = ft.message_id),
                    websearch_to_tsquery('english', query_text)
                )
                ELSE NULL
            END AS fts_rank,
            sem.similarity
        FROM full_text ft
        FULL OUTER JOIN semantic sem ON ft.message_id = sem.message_id
    )
    SELECT
        m.id,
        m.message_data,
        m.timestamp,
        merged.fts_rank,
        merged.similarity,
        merged.hybrid_score
    FROM merged
    JOIN public.storage_messages m ON m.id = merged.message_id
    ORDER BY merged.hybrid_score DESC
    LIMIT match_count;
$$;

-- FTS-only fallback for ADK memory
CREATE OR REPLACE FUNCTION fts_match_storage_memories(
    query_text        text,
    match_count       int,
    filter_app_name   text,
    filter_user_email text
)
RETURNS TABLE (
    message_id    uuid,
    message_data  jsonb,
    msg_timestamp timestamptz,
    fts_rank      float
)
LANGUAGE sql STABLE
SET search_path = ''
AS $$
    SELECT
        m.id,
        m.message_data,
        m.timestamp,
        ts_rank_cd(mem.search_vector, websearch_to_tsquery('english', query_text))::float AS fts_rank
    FROM public.storage_memories mem
    JOIN public.storage_messages m ON m.id = mem.message_id
    WHERE query_text IS NOT NULL
      AND trim(query_text) <> ''
      AND mem.search_vector @@ websearch_to_tsquery('english', query_text)
      AND m.app_name = filter_app_name
      AND m.user_email = filter_user_email
    ORDER BY fts_rank DESC
    LIMIT match_count;
$$;

-- ---------------------------------------------------------------------------
-- Hybrid RPC: Core Brain Slack archive
-- ---------------------------------------------------------------------------

CREATE OR REPLACE FUNCTION hybrid_match_core_brain_messages(
    query_text        text,
    query_embedding   vector(1536),
    match_count       int,
    match_threshold   float,
    filter_channel    text,
    filter_sender     text,
    rrf_k             int,
    fts_weight        float,
    semantic_weight   float
)
RETURNS TABLE (
    channel_id      text,
    message_ts      text,
    thread_root_ts  text,
    user_id         text,
    sender_name     text,
    text            text,
    synced_at       timestamptz,
    fts_rank        float,
    similarity      float,
    hybrid_score    float
)
LANGUAGE sql STABLE
SET search_path = ''
AS $$
    WITH full_text AS (
        SELECT
            cb.channel_id,
            cb.message_ts,
            ROW_NUMBER() OVER (
                ORDER BY ts_rank_cd(cb.search_vector, websearch_to_tsquery('english', query_text)) DESC
            ) AS rank_ix
        FROM public.core_brain_slack_messages cb
        WHERE query_text IS NOT NULL
          AND trim(query_text) <> ''
          AND cb.search_vector @@ websearch_to_tsquery('english', query_text)
          AND (filter_channel IS NULL OR cb.channel_id = filter_channel)
          AND (filter_sender IS NULL OR cb.sender_name ILIKE '%' || filter_sender || '%')
        LIMIT LEAST(match_count, 30) * 2
    ),
    semantic AS (
        SELECT
            cb.channel_id,
            cb.message_ts,
            ROW_NUMBER() OVER (ORDER BY public.cosine_distance(cb.embedding, query_embedding)) AS rank_ix,
            (1 - public.cosine_distance(cb.embedding, query_embedding))::float AS similarity
        FROM public.core_brain_slack_messages cb
        WHERE cb.embedding IS NOT NULL
          AND (filter_channel IS NULL OR cb.channel_id = filter_channel)
          AND (filter_sender IS NULL OR cb.sender_name ILIKE '%' || filter_sender || '%')
          AND (1 - public.cosine_distance(cb.embedding, query_embedding)) > match_threshold
        LIMIT LEAST(match_count, 30) * 2
    ),
    merged AS (
        SELECT
            COALESCE(ft.channel_id, sem.channel_id) AS channel_id,
            COALESCE(ft.message_ts, sem.message_ts) AS message_ts,
            COALESCE(1.0 / (rrf_k + ft.rank_ix), 0.0) * fts_weight
                + COALESCE(1.0 / (rrf_k + sem.rank_ix), 0.0) * semantic_weight AS hybrid_score,
            CASE WHEN ft.rank_ix IS NOT NULL
                THEN ts_rank_cd(
                    (SELECT cb2.search_vector FROM public.core_brain_slack_messages cb2
                     WHERE cb2.channel_id = ft.channel_id AND cb2.message_ts = ft.message_ts),
                    websearch_to_tsquery('english', query_text)
                )
                ELSE NULL
            END AS fts_rank,
            sem.similarity
        FROM full_text ft
        FULL OUTER JOIN semantic sem
            ON ft.channel_id = sem.channel_id AND ft.message_ts = sem.message_ts
    )
    SELECT
        cb.channel_id,
        cb.message_ts,
        cb.thread_root_ts,
        cb.user_id,
        cb.sender_name,
        cb.text,
        cb.synced_at,
        merged.fts_rank,
        merged.similarity,
        merged.hybrid_score
    FROM merged
    JOIN public.core_brain_slack_messages cb
        ON cb.channel_id = merged.channel_id AND cb.message_ts = merged.message_ts
    ORDER BY merged.hybrid_score DESC
    LIMIT match_count;
$$;

-- FTS-only fallback for Core Brain
CREATE OR REPLACE FUNCTION fts_match_core_brain_messages(
    query_text     text,
    match_count    int,
    filter_channel text,
    filter_sender  text
)
RETURNS TABLE (
    channel_id      text,
    message_ts      text,
    thread_root_ts  text,
    user_id         text,
    sender_name     text,
    text            text,
    synced_at       timestamptz,
    fts_rank        float
)
LANGUAGE sql STABLE
SET search_path = ''
AS $$
    SELECT
        cb.channel_id,
        cb.message_ts,
        cb.thread_root_ts,
        cb.user_id,
        cb.sender_name,
        cb.text,
        cb.synced_at,
        ts_rank_cd(cb.search_vector, websearch_to_tsquery('english', query_text))::float AS fts_rank
    FROM public.core_brain_slack_messages cb
    WHERE query_text IS NOT NULL
      AND trim(query_text) <> ''
      AND cb.search_vector @@ websearch_to_tsquery('english', query_text)
      AND (filter_channel IS NULL OR cb.channel_id = filter_channel)
      AND (filter_sender IS NULL OR cb.sender_name ILIKE '%' || filter_sender || '%')
    ORDER BY fts_rank DESC
    LIMIT match_count;
$$;

GRANT EXECUTE ON FUNCTION hybrid_match_storage_memories TO service_role;
GRANT EXECUTE ON FUNCTION fts_match_storage_memories TO service_role;
GRANT EXECUTE ON FUNCTION hybrid_match_core_brain_messages TO service_role;
GRANT EXECUTE ON FUNCTION fts_match_core_brain_messages TO service_role;
