-- Migration: Semantic search for ADK long-term memory (Core Brain pattern)
-- Description: search_text + embedding on storage_memories, HNSW index, match_storage_memories RPC
-- Created: 2026-06-09
-- Requires pgvector (already enabled for Core Brain). Deploy with app code in the same release.

CREATE EXTENSION IF NOT EXISTS vector;

-- ---------------------------------------------------------------------------
-- Step 1 — Denormalized search text + embedding vector on the memory index
-- ---------------------------------------------------------------------------

ALTER TABLE storage_memories ADD COLUMN IF NOT EXISTS search_text TEXT;
ALTER TABLE storage_memories ADD COLUMN IF NOT EXISTS embedding vector(1536);

COMMENT ON COLUMN storage_memories.search_text IS
    'Flattened text from storage_messages.message_data.content.parts; used for embedding';
COMMENT ON COLUMN storage_memories.embedding IS
    'text-embedding-3-large (1536 dims) via LiteLLM; NULL until flush after index insert';

-- Semantic similarity (HNSW, cosine). Partial index: only embedded rows.
CREATE INDEX IF NOT EXISTS idx_storage_memories_embedding
    ON storage_memories
    USING hnsw (embedding vector_cosine_ops)
    WHERE embedding IS NOT NULL;

-- ---------------------------------------------------------------------------
-- Step 2 — RPC for embedding similarity search (called from SupabaseMemoryService)
-- ---------------------------------------------------------------------------

CREATE OR REPLACE FUNCTION match_storage_memories(
    query_embedding   vector(1536),
    match_threshold   float,
    match_count       int,
    filter_app_name   text,
    filter_user_email text
)
RETURNS TABLE (
    message_id    uuid,
    message_data  jsonb,
    msg_timestamp timestamptz,
    similarity    float
)
LANGUAGE sql STABLE
SET search_path = ''
AS $$
    SELECT
        m.id,
        m.message_data,
        m.timestamp,
        1 - public.cosine_distance(mem.embedding, query_embedding) AS similarity
    FROM public.storage_memories mem
    JOIN public.storage_messages m ON m.id = mem.message_id
    WHERE mem.embedding IS NOT NULL
      AND m.app_name = filter_app_name
      AND m.user_email = filter_user_email
      AND 1 - public.cosine_distance(mem.embedding, query_embedding) > match_threshold
    ORDER BY public.cosine_distance(mem.embedding, query_embedding)
    LIMIT match_count;
$$;

COMMENT ON FUNCTION match_storage_memories IS
    'Semantic search over indexed ADK session messages for a given app/user scope';

GRANT EXECUTE ON FUNCTION match_storage_memories TO service_role;
