-- In-flight Slack turns + cron/CI continue-after-deploy checkpoints.

-- Slack-bot process-local `_active_runs` dies with the pod. Persist enough
-- identity for the new replica to resume `/run_sse` into the same thread.
CREATE TABLE IF NOT EXISTS public.slack_in_flight_turns (
    thread_ts      TEXT PRIMARY KEY,
    channel_id     TEXT NOT NULL,
    session_id     TEXT NOT NULL,
    user_id        TEXT NOT NULL,
    slack_user_id  TEXT,
    team_id        TEXT,
    stop_button_ts TEXT,
    stream_ts      TEXT,
    stream_text    TEXT NOT NULL DEFAULT '',
    auth_context   JSONB,
    status         TEXT NOT NULL DEFAULT 'running',
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT slack_in_flight_turns_status_check
        CHECK (status IN ('running', 'interrupted'))
);

CREATE INDEX IF NOT EXISTS slack_in_flight_turns_status_idx
    ON public.slack_in_flight_turns (status);

ALTER TABLE public.slack_in_flight_turns ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS service_role_full_access ON public.slack_in_flight_turns;
CREATE POLICY service_role_full_access ON public.slack_in_flight_turns
    FOR ALL
    TO service_role
    USING (true)
    WITH CHECK (true);

GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.slack_in_flight_turns
    TO service_role;

-- Cron: checkpoint the active run so a new conductor-server replica can continue.
ALTER TABLE public.cron_jobs
    ADD COLUMN IF NOT EXISTS active_run JSONB;

-- CI: persist ADK session identity and allow interrupted rows to be claimed.
ALTER TABLE public.ci_browser_jobs
    ADD COLUMN IF NOT EXISTS user_id TEXT;
ALTER TABLE public.ci_browser_jobs
    ADD COLUMN IF NOT EXISTS session_id TEXT;

CREATE OR REPLACE FUNCTION public.ci_browser_jobs_claim_next()
RETURNS public.ci_browser_jobs
LANGUAGE plpgsql
AS $$
DECLARE
    v_row public.ci_browser_jobs%ROWTYPE;
BEGIN
    SELECT * INTO v_row
    FROM public.ci_browser_jobs
    WHERE status IN ('pending', 'interrupted')
    ORDER BY
        CASE WHEN status = 'interrupted' THEN 0 ELSE 1 END,
        created_at ASC
    LIMIT 1
    FOR UPDATE SKIP LOCKED;

    IF v_row.id IS NOT NULL THEN
        UPDATE public.ci_browser_jobs
        SET status = 'running', updated_at = now()
        WHERE id = v_row.id
        RETURNING * INTO v_row;
    END IF;

    RETURN v_row;
END;
$$;

GRANT EXECUTE ON FUNCTION public.ci_browser_jobs_claim_next() TO service_role;
