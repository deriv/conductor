-- Stash of Slack turns that never reached the ADK server.
--
-- Thread context lives only in the ADK session; the bot never re-reads the
-- Slack transcript.  A turn killed by a connect-phase transport error (pod
-- draining, ConnectError/ConnectTimeout/PoolTimeout) is never appended to the
-- session, so the next thread message would run with an empty history.  This
-- table persists the lost query text keyed by thread_ts so the next message
-- in the thread can replay it as context.

CREATE TABLE IF NOT EXISTS public.slack_failed_turns (
    thread_ts      TEXT PRIMARY KEY,
    channel_id     TEXT NOT NULL,
    failed_queries JSONB NOT NULL DEFAULT '[]'::jsonb,
    error_type     TEXT,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

ALTER TABLE public.slack_failed_turns ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS service_role_full_access ON public.slack_failed_turns;
CREATE POLICY service_role_full_access ON public.slack_failed_turns
    FOR ALL
    TO service_role
    USING (true)
    WITH CHECK (true);

GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.slack_failed_turns
    TO service_role;
