-- Incremental Slack sync tables for bughunt dumps + lazy image descriptions.
-- Contains Slack user ids/emails and message text — service_role only (mirrors
-- bughunt_transcripts / bughunt_tasks).

-- ---------------------------------------------------------------------------
-- Tables
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS public.slack_channel_sync (
    channel_id     TEXT PRIMARY KEY,
    channel_name   TEXT NOT NULL,
    oldest_ts      TEXT,
    latest_ts      TEXT,
    last_synced_at TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS public.slack_messages (
    channel_id  TEXT NOT NULL,
    ts          TEXT NOT NULL,
    ts_time     TIMESTAMPTZ GENERATED ALWAYS AS
                  (to_timestamp(split_part(ts, '.', 1)::bigint)) STORED,
    thread_ts   TEXT,
    user_id     TEXT,
    user_name   TEXT,
    user_email  TEXT,
    text        TEXT NOT NULL DEFAULT '',
    reactions   JSONB NOT NULL DEFAULT '[]'::jsonb,
    files       JSONB NOT NULL DEFAULT '[]'::jsonb,
    raw         JSONB,
    PRIMARY KEY (channel_id, ts)
);

CREATE INDEX IF NOT EXISTS idx_slack_messages_channel_time
    ON public.slack_messages (channel_id, ts_time);

CREATE INDEX IF NOT EXISTS idx_slack_messages_thread
    ON public.slack_messages (channel_id, thread_ts)
    WHERE thread_ts IS NOT NULL;

CREATE TABLE IF NOT EXISTS public.bughunt_image_notes (
    file_id      TEXT PRIMARY KEY,
    channel_id   TEXT NOT NULL,
    message_ts   TEXT NOT NULL,
    description  TEXT NOT NULL,
    model        TEXT NOT NULL,
    described_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ---------------------------------------------------------------------------
-- Transcripts: nullable text + window bounds + append checkpoint
-- ---------------------------------------------------------------------------

ALTER TABLE public.bughunt_transcripts
    ALTER COLUMN transcript_text DROP NOT NULL;

ALTER TABLE public.bughunt_transcripts
    ADD COLUMN IF NOT EXISTS window_oldest_ts TEXT,
    ADD COLUMN IF NOT EXISTS window_latest_ts TEXT,
    ADD COLUMN IF NOT EXISTS last_appended_ts TEXT;

-- ---------------------------------------------------------------------------
-- Row Level Security
-- ---------------------------------------------------------------------------

ALTER TABLE public.slack_channel_sync ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.slack_messages ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.bughunt_image_notes ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS slack_channel_sync_service_role ON public.slack_channel_sync;
CREATE POLICY slack_channel_sync_service_role
    ON public.slack_channel_sync
    FOR ALL
    TO service_role
    USING (true)
    WITH CHECK (true);

DROP POLICY IF EXISTS slack_messages_service_role ON public.slack_messages;
CREATE POLICY slack_messages_service_role
    ON public.slack_messages
    FOR ALL
    TO service_role
    USING (true)
    WITH CHECK (true);

DROP POLICY IF EXISTS bughunt_image_notes_service_role ON public.bughunt_image_notes;
CREATE POLICY bughunt_image_notes_service_role
    ON public.bughunt_image_notes
    FOR ALL
    TO service_role
    USING (true)
    WITH CHECK (true);

GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.slack_channel_sync TO service_role;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.slack_messages TO service_role;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.bughunt_image_notes TO service_role;

COMMENT ON TABLE public.slack_channel_sync IS
    'Per-channel Slack sync watermark for incremental bughunt dumps.';
COMMENT ON TABLE public.slack_messages IS
    'One row per Slack message (parents + replies); upserted per dump batch.';
COMMENT ON TABLE public.bughunt_image_notes IS
    'Durable vision descriptions keyed by Slack file id (describe-once cache).';
COMMENT ON COLUMN public.bughunt_transcripts.transcript_text IS
    'Legacy full-text blob; NULL for new dumps rendered on demand from slack_messages.';
COMMENT ON COLUMN public.bughunt_transcripts.last_appended_ts IS
    'Scratchpad append checkpoint — skip re-appending messages at or before this ts.';
