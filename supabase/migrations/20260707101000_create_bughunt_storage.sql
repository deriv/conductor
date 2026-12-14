-- Durable storage for bughunt Slack transcripts and extracted bug tasks.
--
-- Transcripts contain Slack user ids/emails and full channel text, so access is
-- restricted to server-side service_role clients only.

-- ---------------------------------------------------------------------------
-- Tables
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS public.bughunt_transcripts (
    id                 UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    session_id         TEXT,
    app_name           TEXT NOT NULL DEFAULT 'bughunt_agent',
    slack_channel_id   TEXT NOT NULL,
    slack_channel_name TEXT NOT NULL,
    slack_thread_ts    TEXT,
    requested_by       TEXT,
    lookback_days      INTEGER NOT NULL DEFAULT 0 CHECK (lookback_days >= 0),
    message_count      INTEGER NOT NULL DEFAULT 0 CHECK (message_count >= 0),
    transcript_text    TEXT NOT NULL,
    preview_text       TEXT NOT NULL,
    executor_dump_path TEXT,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS public.bughunt_tasks (
    id                   UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    transcript_id        UUID NOT NULL REFERENCES public.bughunt_transcripts(id) ON DELETE CASCADE,
    bug_name             TEXT NOT NULL,
    bug_domain           TEXT NOT NULL CHECK (bug_domain IN ('mobile', 'web', 'secondary', 'unknown')),
    category             TEXT NOT NULL,
    description          TEXT NOT NULL,
    status               TEXT NOT NULL CHECK (status IN ('to_do', 'in_progress', 'released', 'done', 'blocked', 'wont_fix')),
    confidence           TEXT NOT NULL CHECK (confidence IN ('high', 'medium', 'low')),
    priority             TEXT NOT NULL CHECK (priority IN ('P0', 'P1', 'P2', 'P3')),
    assigned_to          TEXT,
    suggested_assignee   TEXT,
    suggestion_reasoning TEXT,
    source               JSONB NOT NULL DEFAULT '{}'::jsonb,
    labels               JSONB NOT NULL DEFAULT '[]'::jsonb,
    raw_issue            JSONB NOT NULL,
    github_repository    TEXT,
    github_issue_number  INTEGER,
    github_issue_url     TEXT,
    created_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at           TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ---------------------------------------------------------------------------
-- Indexes
-- ---------------------------------------------------------------------------

CREATE INDEX IF NOT EXISTS idx_bughunt_transcripts_channel_created
    ON public.bughunt_transcripts (slack_channel_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_bughunt_transcripts_thread_ts
    ON public.bughunt_transcripts (slack_thread_ts)
    WHERE slack_thread_ts IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_bughunt_transcripts_session_id
    ON public.bughunt_transcripts (session_id)
    WHERE session_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_bughunt_tasks_transcript_id
    ON public.bughunt_tasks (transcript_id);

CREATE INDEX IF NOT EXISTS idx_bughunt_tasks_priority
    ON public.bughunt_tasks (priority);

CREATE INDEX IF NOT EXISTS idx_bughunt_tasks_status
    ON public.bughunt_tasks (status);

CREATE INDEX IF NOT EXISTS idx_bughunt_tasks_github_issue_url
    ON public.bughunt_tasks (github_issue_url)
    WHERE github_issue_url IS NOT NULL;

-- ---------------------------------------------------------------------------
-- Trigger: refresh updated_at on task update
-- ---------------------------------------------------------------------------

CREATE OR REPLACE FUNCTION public.touch_bughunt_tasks_updated_at()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    NEW.updated_at = now();
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS touch_bughunt_tasks_updated_at
    ON public.bughunt_tasks;

CREATE TRIGGER touch_bughunt_tasks_updated_at
    BEFORE UPDATE ON public.bughunt_tasks
    FOR EACH ROW
    EXECUTE FUNCTION public.touch_bughunt_tasks_updated_at();

-- ---------------------------------------------------------------------------
-- Row Level Security
-- ---------------------------------------------------------------------------

ALTER TABLE public.bughunt_transcripts ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.bughunt_tasks ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS bughunt_transcripts_service_role ON public.bughunt_transcripts;
CREATE POLICY bughunt_transcripts_service_role
    ON public.bughunt_transcripts
    FOR ALL
    TO service_role
    USING (true)
    WITH CHECK (true);

DROP POLICY IF EXISTS bughunt_tasks_service_role ON public.bughunt_tasks;
CREATE POLICY bughunt_tasks_service_role
    ON public.bughunt_tasks
    FOR ALL
    TO service_role
    USING (true)
    WITH CHECK (true);

GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.bughunt_transcripts TO service_role;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.bughunt_tasks TO service_role;

COMMENT ON TABLE public.bughunt_transcripts IS
    'Durable bughunt Slack channel transcripts captured by bughunt_agent; contains Slack identifiers and emails.';
COMMENT ON TABLE public.bughunt_tasks IS
    'Structured bug tasks extracted from bughunt transcripts, optionally linked to created GitHub issues.';
COMMENT ON COLUMN public.bughunt_tasks.raw_issue IS
    'Original JSON payload returned by bughunt_issue_extractor for audit and schema-evolution tolerance.';
