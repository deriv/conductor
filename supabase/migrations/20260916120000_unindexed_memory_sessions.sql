-- Migration: unindexed_memory_sessions RPC for the ADK memory reconciler
-- Description: Returns sessions that have recent text-bearing storage_messages
--              rows with no storage_memories row — i.e. turns whose background
--              memory save was lost (SIGKILL/OOM between turn end and save
--              completion). The conductor-server MemoryReconciler periodically
--              re-runs add_session_to_memory for them (zero per-turn latency,
--              no permanent memory loss).
-- Created: 2026-09-16
-- Deploy app code in the same release as this migration.

CREATE OR REPLACE FUNCTION unindexed_memory_sessions(
    since TIMESTAMPTZ,
    max_sessions INT DEFAULT 100
)
RETURNS TABLE (app_name TEXT, user_email TEXT, session_id TEXT)
LANGUAGE sql
STABLE
AS $$
    SELECT DISTINCT m.app_name, m.user_email, m.session_id
    FROM public.storage_messages m
    WHERE m.timestamp >= since
      -- Mirrors _has_content_parts + _message_text in src/memory/supabase.py:
      -- a non-empty content.parts array with at least one non-empty text part.
      AND jsonb_typeof(m.message_data -> 'content' -> 'parts') = 'array'
      AND EXISTS (
          SELECT 1
          FROM jsonb_array_elements(m.message_data -> 'content' -> 'parts') AS p
          WHERE NULLIF(btrim(p ->> 'text'), '') IS NOT NULL
      )
      AND NOT EXISTS (
          SELECT 1
          FROM public.storage_memories mem
          WHERE mem.message_id = m.id
      )
    LIMIT max_sessions;
$$;

GRANT EXECUTE ON FUNCTION unindexed_memory_sessions(TIMESTAMPTZ, INT) TO service_role;

COMMENT ON FUNCTION unindexed_memory_sessions IS
    'Sessions with recent text messages missing from storage_memories; re-indexed by the conductor-server memory reconciler after lost background saves';
