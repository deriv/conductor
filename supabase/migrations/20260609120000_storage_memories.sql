-- Migration: Normalized ADK storage schema + long-term memory index
-- Description: storage_apps registry, composite storage_app_states, storage_messages.id,
--              session FKs with CASCADE, storage_memories message index, views/RLS/GRANTs
-- Created: 2026-06-09
-- Deploy app code in the same release as this migration.

-- ---------------------------------------------------------------------------
-- Step 1 — Create storage_apps registry
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS storage_apps (
    app_name   TEXT PRIMARY KEY,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

INSERT INTO storage_apps (app_name)
SELECT DISTINCT
    CASE WHEN app_name LIKE '%:%' THEN split_part(app_name, ':', 1) ELSE app_name END
FROM storage_app_states
ON CONFLICT (app_name) DO NOTHING;

INSERT INTO storage_apps (app_name)
SELECT DISTINCT app_name FROM (
    SELECT app_name FROM storage_sessions
    UNION SELECT app_name FROM storage_messages
    UNION SELECT app_name FROM storage_user_states
) t
WHERE app_name IS NOT NULL
ON CONFLICT (app_name) DO NOTHING;

-- ---------------------------------------------------------------------------
-- Step 2 — Restructure storage_app_states (scoped app fix)
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS storage_app_states_v2 (
    app_name    TEXT NOT NULL REFERENCES storage_apps(app_name),
    user_email  TEXT NOT NULL DEFAULT '',
    state       JSONB NOT NULL DEFAULT '{}'::jsonb,
    PRIMARY KEY (app_name, user_email)
);

INSERT INTO storage_app_states_v2 (app_name, user_email, state)
SELECT app_name, '', state
FROM storage_app_states
WHERE app_name NOT LIKE '%:%'
ON CONFLICT (app_name, user_email) DO NOTHING;

INSERT INTO storage_app_states_v2 (app_name, user_email, state)
SELECT split_part(app_name, ':', 1), lower(split_part(app_name, ':', 2)), state
FROM storage_app_states
WHERE app_name LIKE '%:%'
ON CONFLICT (app_name, user_email) DO UPDATE SET state = EXCLUDED.state;

-- Swap tables (legacy kept for rollback; drop in follow-up migration)
ALTER TABLE storage_app_states RENAME TO storage_app_states_legacy;
ALTER TABLE storage_app_states_v2 RENAME TO storage_app_states;

CREATE INDEX IF NOT EXISTS idx_storage_app_states_state_gin
    ON storage_app_states USING GIN (state);

-- Recreate discovery_agent helper views
DROP VIEW IF EXISTS discovery_agent_credentials;
CREATE VIEW discovery_agent_credentials
WITH (security_invoker = true) AS
SELECT user_email, key, value::text AS value
FROM storage_app_states,
     jsonb_each_text(state -> '_credentials')
WHERE app_name = 'discovery_agent' AND user_email <> '';

COMMENT ON VIEW discovery_agent_credentials IS
    'Per-user Web Quality Automation Engineer credential keys (app_name discovery_agent). Read-only.';

DROP VIEW IF EXISTS discovery_agent_procedures;
CREATE VIEW discovery_agent_procedures
WITH (security_invoker = true) AS
SELECT user_email, key AS name, value::text AS steps
FROM storage_app_states,
     jsonb_each_text(state -> '_procedures')
WHERE app_name = 'discovery_agent' AND user_email <> '';

COMMENT ON VIEW discovery_agent_procedures IS
    'Per-user Web Quality Automation Engineer procedure entries (app_name discovery_agent). Read-only.';

REVOKE ALL ON discovery_agent_credentials FROM PUBLIC;
REVOKE ALL ON discovery_agent_procedures FROM PUBLIC;
GRANT SELECT ON discovery_agent_credentials TO service_role;
GRANT SELECT ON discovery_agent_procedures TO service_role;
GRANT SELECT ON discovery_agent_credentials TO authenticated;
GRANT SELECT ON discovery_agent_procedures TO authenticated;
REVOKE ALL ON discovery_agent_credentials FROM anon;
REVOKE ALL ON discovery_agent_procedures FROM anon;

-- ---------------------------------------------------------------------------
-- Step 3 — Add storage_messages.id
-- ---------------------------------------------------------------------------

ALTER TABLE storage_messages ADD COLUMN IF NOT EXISTS id UUID DEFAULT gen_random_uuid();
UPDATE storage_messages SET id = gen_random_uuid() WHERE id IS NULL;
ALTER TABLE storage_messages ALTER COLUMN id SET NOT NULL;
ALTER TABLE storage_messages ALTER COLUMN id SET DEFAULT gen_random_uuid();

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'storage_messages_pkey'
          AND conrelid = 'public.storage_messages'::regclass
    ) THEN
        ALTER TABLE storage_messages ADD CONSTRAINT storage_messages_pkey PRIMARY KEY (id);
    END IF;
END $$;

-- Pre-flight: historical rows can share (app_name, user_email, session_id, timestamp)
-- when concurrent append_event calls reused the same session update_time.
-- CREATE UNIQUE INDEX IF NOT EXISTS only skips when the index exists — it does not
-- tolerate duplicate key values and would abort the migration.
DO $$
DECLARE
    duplicate_groups bigint;
    duplicate_rows bigint;
BEGIN
    SELECT COUNT(*), COALESCE(SUM(cnt - 1), 0)
    INTO duplicate_groups, duplicate_rows
    FROM (
        SELECT COUNT(*) AS cnt
        FROM storage_messages
        GROUP BY app_name, user_email, session_id, timestamp
        HAVING COUNT(*) > 1
    ) d;

    IF duplicate_groups = 0 THEN
        RAISE NOTICE
            'storage_messages: no duplicate (app_name, user_email, session_id, timestamp) rows';
        RETURN;
    END IF;

    RAISE NOTICE
        'storage_messages: % duplicate timestamp group(s), % extra row(s) — deduplicating before unique index',
        duplicate_groups, duplicate_rows;

    -- Drop byte-identical replays (keep the row with the smallest id).
    DELETE FROM storage_messages AS victim
    USING storage_messages AS keeper
    WHERE victim.app_name = keeper.app_name
      AND victim.user_email = keeper.user_email
      AND victim.session_id = keeper.session_id
      AND victim.timestamp = keeper.timestamp
      AND victim.message_data = keeper.message_data
      AND victim.id > keeper.id;

    -- Nudge remaining collisions by 1 µs per row (ordered by id) so every event is kept.
    WITH ranked AS (
        SELECT
            id,
            ROW_NUMBER() OVER (
                PARTITION BY app_name, user_email, session_id, timestamp
                ORDER BY id
            ) AS rn
        FROM storage_messages
    )
    UPDATE storage_messages AS m
    SET timestamp = m.timestamp + ((r.rn - 1) * INTERVAL '1 microsecond')
    FROM ranked r
    WHERE m.id = r.id
      AND r.rn > 1;

    IF EXISTS (
        SELECT 1
        FROM storage_messages
        GROUP BY app_name, user_email, session_id, timestamp
        HAVING COUNT(*) > 1
    ) THEN
        RAISE EXCEPTION
            'storage_messages still has duplicate (app_name, user_email, session_id, timestamp) after deduplication';
    END IF;
END $$;

CREATE UNIQUE INDEX IF NOT EXISTS idx_storage_messages_session_event
    ON storage_messages (app_name, user_email, session_id, timestamp);

-- ---------------------------------------------------------------------------
-- Step 4 — Backfill orphan sessions
-- ---------------------------------------------------------------------------

INSERT INTO storage_apps (app_name)
SELECT DISTINCT m.app_name
FROM storage_messages m
LEFT JOIN storage_apps a ON a.app_name = m.app_name
WHERE a.app_name IS NULL AND m.app_name IS NOT NULL
ON CONFLICT (app_name) DO NOTHING;

INSERT INTO storage_sessions (app_name, user_email, id, state, create_time, update_time)
SELECT m.app_name, m.user_email, m.session_id, '{}'::jsonb,
       MIN(m.timestamp), MIN(m.timestamp)
FROM storage_messages m
LEFT JOIN storage_sessions s
  ON s.app_name = m.app_name AND s.user_email = m.user_email AND s.id = m.session_id
WHERE s.id IS NULL
GROUP BY m.app_name, m.user_email, m.session_id
ON CONFLICT (app_name, user_email, id) DO NOTHING;

-- ---------------------------------------------------------------------------
-- Step 5 — FK constraints
-- ---------------------------------------------------------------------------

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'storage_sessions_app_name_fkey'
    ) THEN
        ALTER TABLE storage_sessions
            ADD CONSTRAINT storage_sessions_app_name_fkey
            FOREIGN KEY (app_name) REFERENCES storage_apps(app_name) NOT VALID;
    END IF;
END $$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'storage_user_states_app_name_fkey'
    ) THEN
        ALTER TABLE storage_user_states
            ADD CONSTRAINT storage_user_states_app_name_fkey
            FOREIGN KEY (app_name) REFERENCES storage_apps(app_name) NOT VALID;
    END IF;
END $$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'storage_messages_session_fkey'
    ) THEN
        ALTER TABLE storage_messages
            ADD CONSTRAINT storage_messages_session_fkey
            FOREIGN KEY (app_name, user_email, session_id)
            REFERENCES storage_sessions(app_name, user_email, id)
            ON DELETE CASCADE
            NOT VALID;
    END IF;
END $$;

ALTER TABLE storage_sessions VALIDATE CONSTRAINT storage_sessions_app_name_fkey;
ALTER TABLE storage_user_states VALIDATE CONSTRAINT storage_user_states_app_name_fkey;
ALTER TABLE storage_messages VALIDATE CONSTRAINT storage_messages_session_fkey;

-- ---------------------------------------------------------------------------
-- Step 6 — storage_memories (message index)
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS storage_memories (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    message_id  UUID NOT NULL UNIQUE REFERENCES storage_messages(id) ON DELETE CASCADE,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_storage_memories_message ON storage_memories (message_id);

-- ---------------------------------------------------------------------------
-- Step 7 — RLS, GRANTs, policy fixes
-- ---------------------------------------------------------------------------

ALTER TABLE storage_apps ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS "Service role has full access to storage_apps" ON storage_apps;
CREATE POLICY "Service role has full access to storage_apps" ON storage_apps
    FOR ALL TO service_role USING (true) WITH CHECK (true);
GRANT ALL ON storage_apps TO service_role;

ALTER TABLE storage_memories ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS "Service role has full access to storage_memories" ON storage_memories;
CREATE POLICY "Service role has full access to storage_memories" ON storage_memories
    FOR ALL TO service_role USING (true) WITH CHECK (true);
DROP POLICY IF EXISTS "Users can read their own memories" ON storage_memories;
CREATE POLICY "Users can read their own memories" ON storage_memories
    FOR SELECT USING (
        EXISTS (
            SELECT 1 FROM storage_messages m
            WHERE m.id = storage_memories.message_id
              AND (
                  m.user_email = current_setting('request.jwt.claims', true)::json->>'sub'
                  OR m.user_email = current_setting('app.user_id', true)
              )
        )
    );
GRANT ALL ON storage_memories TO service_role;

-- Service role on new storage_app_states (policies moved from legacy table on rename)
ALTER TABLE storage_app_states ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS "Service role has full access to app_states" ON storage_app_states;
CREATE POLICY "Service role has full access to app_states" ON storage_app_states
    FOR ALL TO service_role USING (true) WITH CHECK (true);
GRANT ALL ON storage_app_states TO service_role;

DROP POLICY IF EXISTS "Authenticated users can read discovery_agent app state"
    ON storage_app_states;
CREATE POLICY "Authenticated users can read discovery_agent app state"
    ON storage_app_states FOR SELECT TO authenticated
    USING (app_name = 'discovery_agent' AND user_email = '');

COMMENT ON TABLE storage_apps IS 'Central registry of ADK app names; parent for all storage_* tables';
COMMENT ON TABLE storage_memories IS 'Long-term memory index: one row per searchable message (FK to storage_messages)';
COMMENT ON TABLE storage_app_states IS
    'App-level JSONB state. user_email empty string = global ADK app state; non-empty = per-user scoped state';

-- ---------------------------------------------------------------------------
-- Step 8 — Query performance indexes (application hot paths)
-- ---------------------------------------------------------------------------

-- get_session / append_event / add_session_to_memory: messages per session, newest first
CREATE INDEX IF NOT EXISTS idx_storage_messages_timestamp
    ON storage_messages (app_name, user_email, session_id, timestamp DESC);

-- list_sessions: sessions for one user, newest first
CREATE INDEX IF NOT EXISTS idx_storage_sessions_update_time
    ON storage_sessions (app_name, user_email, update_time DESC);

-- list_sessions(app_name) with no user filter — app-wide session listing
CREATE INDEX IF NOT EXISTS idx_storage_sessions_app_update_time
    ON storage_sessions (app_name, update_time DESC);

-- search_memory: all messages for a user within an app (joined to storage_memories)
CREATE INDEX IF NOT EXISTS idx_storage_messages_user_scope
    ON storage_messages (app_name, user_email);

-- stamp_slack_reply: latest unstamped model reply per session
CREATE INDEX IF NOT EXISTS idx_storage_messages_unstamped_model
    ON storage_messages (app_name, user_email, session_id, timestamp DESC)
    WHERE slack_message_ts IS NULL
      AND (message_data->'content'->>'role') = 'model';

-- discovery_agent credentials/procedures views and memory_storage per-user rows
CREATE INDEX IF NOT EXISTS idx_storage_app_states_discovery_scoped
    ON storage_app_states (user_email)
    WHERE app_name = 'discovery_agent' AND user_email <> '';

-- list_sessions(user_id=None): fetch all user states for an app
CREATE INDEX IF NOT EXISTS idx_storage_user_states_app_name
    ON storage_user_states (app_name);
