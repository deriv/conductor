-- Bughunt batch progress — scratch/ephemeral fan-in state for the nightly
-- bughunt cron batch.
--
-- This table is intentionally NOT a permanent record: a batch's row is
-- deleted (via bughunt_batch_reset) as soon as its last expected member
-- reports in, so under normal operation this table stays empty. Batch
-- membership is keyed by a fixed `batch_id` (e.g. "bughunt-nightly"), not a
-- calendar date, because the member cron jobs run overnight and can straddle
-- UTC midnight — matching by date would split one logical batch in two.

CREATE TABLE IF NOT EXISTS public.bughunt_batch_progress (
    batch_id       TEXT        PRIMARY KEY,                  -- e.g. "bughunt-nightly"
    expected_count INTEGER     NOT NULL,                      -- # of enabled jobs tagged into this batch
    members        JSONB       NOT NULL DEFAULT '{}'::jsonb,  -- { job_id: {channel_id, channel_name, status, finished_at} }
    closed         BOOLEAN     NOT NULL DEFAULT false,        -- true once the summary for this cycle has fired
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ---------------------------------------------------------------------------
-- Row-Level Security
-- ---------------------------------------------------------------------------

ALTER TABLE public.bughunt_batch_progress ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS service_role_full_access ON public.bughunt_batch_progress;
CREATE POLICY service_role_full_access ON public.bughunt_batch_progress
    FOR ALL
    TO service_role
    USING (true)
    WITH CHECK (true);

-- Only reachable via the backend process (same trust boundary as cron_jobs).
DROP POLICY IF EXISTS anon_full_access ON public.bughunt_batch_progress;
CREATE POLICY anon_full_access ON public.bughunt_batch_progress
    FOR ALL
    TO anon
    USING (true)
    WITH CHECK (true);

GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.bughunt_batch_progress TO anon, service_role;

-- ---------------------------------------------------------------------------
-- bughunt_batch_record: atomic "record my completion, tell me if I'm last"
-- ---------------------------------------------------------------------------
-- Each bughunt job calls this once when it finishes. Postgres row-locks the
-- batch row during the UPSERT, so concurrent completions serialize safely —
-- exactly one caller ever observes `should_post = true` for a given cycle.

CREATE OR REPLACE FUNCTION public.bughunt_batch_record(
    p_batch_id TEXT,
    p_job_id TEXT,
    p_channel_id TEXT,
    p_channel_name TEXT,
    p_status TEXT,
    p_expected_count INTEGER
) RETURNS TABLE(should_post BOOLEAN, members JSONB)
LANGUAGE plpgsql
AS $$
DECLARE
    v_row   public.bughunt_batch_progress%ROWTYPE;
    v_entry JSONB;
BEGIN
    v_entry := jsonb_build_object(
        p_job_id, jsonb_build_object(
            'channel_id', p_channel_id,
            'channel_name', p_channel_name,
            'status', p_status,
            'finished_at', now()
        )
    );

    INSERT INTO public.bughunt_batch_progress (batch_id, expected_count, members)
    VALUES (p_batch_id, p_expected_count, v_entry)
    ON CONFLICT (batch_id) DO UPDATE
        SET members = CASE
                -- A closed batch is already being summarized/reset by another
                -- caller; don't let a late/duplicate call reopen it.
                WHEN public.bughunt_batch_progress.closed THEN public.bughunt_batch_progress.members
                ELSE public.bughunt_batch_progress.members || v_entry
            END,
            expected_count = p_expected_count,
            updated_at = now()
    RETURNING * INTO v_row;

    IF NOT v_row.closed
       AND (SELECT count(*) FROM jsonb_object_keys(v_row.members)) >= v_row.expected_count THEN
        UPDATE public.bughunt_batch_progress SET closed = true WHERE batch_id = v_row.batch_id;
        RETURN QUERY SELECT true, v_row.members;
    ELSE
        RETURN QUERY SELECT false, v_row.members;
    END IF;
END;
$$;

GRANT EXECUTE ON FUNCTION public.bughunt_batch_record(TEXT, TEXT, TEXT, TEXT, TEXT, INTEGER)
    TO anon, service_role;

-- ---------------------------------------------------------------------------
-- bughunt_batch_reset: wipe a batch's scratch row after its summary is posted
-- (or to force-clear a stale/stuck batch from a deadline sweep).
-- ---------------------------------------------------------------------------

CREATE OR REPLACE FUNCTION public.bughunt_batch_reset(p_batch_id TEXT) RETURNS VOID
LANGUAGE sql
AS $$
    DELETE FROM public.bughunt_batch_progress WHERE batch_id = p_batch_id;
$$;

GRANT EXECUTE ON FUNCTION public.bughunt_batch_reset(TEXT) TO anon, service_role;
