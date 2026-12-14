-- ---------------------------------------------------------------------------
-- Dashboard query indexes
-- ---------------------------------------------------------------------------
-- The existing indexes on storage_messages and storage_sessions both lead with
-- (app_name, user_email), which suits the ADK runtime (it always scopes reads
-- to a single app + user). The dashboard, however, runs cross-app / cross-user
-- analytics that filter by session_id, timestamp, or update_time WITHOUT those
-- leading columns -- so none of the existing indexes are usable and every query
-- falls back to a sequential scan of the full table (plus a sort for ORDER BY).
-- With ~92k rows in storage_messages, concurrent scans hit the statement
-- timeout.
--
-- These indexes lead with the columns the dashboard actually filters on.
-- All are additive and created IF NOT EXISTS, so re-running is safe.
-- ---------------------------------------------------------------------------

-- Conversation viewer: buildDisplaySessions filters `session_id IN (...)` and
-- orders by timestamp; scanSessionParticipants filters `session_id IN (...)`.
-- Leading with session_id makes the IN-filter an index range scan, and the
-- trailing timestamp lets Postgres return rows already ordered (no sort).
CREATE INDEX IF NOT EXISTS "idx_storage_messages_session_id_timestamp"
    ON "public"."storage_messages" ("session_id", "timestamp");

-- Dashboard usage scans (scanModelResponses / scanHumanTurns) filter
-- storage_messages by a `timestamp` range (the default date range is the
-- current month). A timestamp-leading index lets those scans touch only the
-- rows in range instead of the whole table.
CREATE INDEX IF NOT EXISTS "idx_storage_messages_ts"
    ON "public"."storage_messages" ("timestamp");

-- Conversation session listing (loadSessionRows) filters/orders
-- storage_sessions by `update_time` across all apps/users. update_time-leading
-- index serves both the range filter and the ORDER BY update_time DESC.
CREATE INDEX IF NOT EXISTS "idx_storage_sessions_update_time_global"
    ON "public"."storage_sessions" ("update_time" DESC);
