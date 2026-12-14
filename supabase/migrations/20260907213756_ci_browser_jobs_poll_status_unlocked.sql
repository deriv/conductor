-- Do not FOR UPDATE the row on a status read. claim_next uses
-- FOR UPDATE SKIP LOCKED; a client poll that locks the only pending row
-- makes the worker skip it and sleep, which surfaces as
-- "poller unavailable for 60s" under concurrent GitHub Actions polls.
-- The stale-fail UPDATE still filters on status so a claim that lands
-- between the SELECT and UPDATE cannot be overwritten.

CREATE OR REPLACE FUNCTION public.ci_browser_jobs_poll_status(
    p_job_id UUID,
    p_stale_after_seconds INTEGER DEFAULT 60
)
RETURNS public.ci_browser_jobs
LANGUAGE plpgsql
AS $$
DECLARE
    v_row public.ci_browser_jobs%ROWTYPE;
    v_stale_after INTERVAL;
BEGIN
    IF p_stale_after_seconds IS NULL OR p_stale_after_seconds < 1 THEN
        RAISE EXCEPTION 'p_stale_after_seconds must be >= 1';
    END IF;
    v_stale_after := make_interval(secs => p_stale_after_seconds);

    SELECT * INTO v_row
    FROM public.ci_browser_jobs
    WHERE id = p_job_id;

    IF NOT FOUND THEN
        RETURN NULL;
    END IF;

    IF v_row.status = 'pending'
       AND v_row.created_at < now() - v_stale_after THEN
        UPDATE public.ci_browser_jobs
        SET
            status = 'failed',
            result_text = 'Timed out waiting for conductor-server to claim the job '
                || '(poller unavailable for '
                || p_stale_after_seconds::text
                || 's).',
            updated_at = now()
        WHERE id = p_job_id
          AND status = 'pending'
        RETURNING * INTO v_row;
        IF NOT FOUND THEN
            SELECT * INTO v_row
            FROM public.ci_browser_jobs
            WHERE id = p_job_id;
        END IF;
    ELSIF v_row.status = 'running'
          AND v_row.updated_at < now() - v_stale_after THEN
        UPDATE public.ci_browser_jobs
        SET
            status = 'failed',
            result_text = 'conductor-server stopped heartbeating this job '
                || '(worker lost for '
                || p_stale_after_seconds::text
                || 's).',
            updated_at = now()
        WHERE id = p_job_id
          AND status = 'running'
        RETURNING * INTO v_row;
        IF NOT FOUND THEN
            SELECT * INTO v_row
            FROM public.ci_browser_jobs
            WHERE id = p_job_id;
        END IF;
    END IF;

    RETURN v_row;
END;
$$;

GRANT EXECUTE ON FUNCTION public.ci_browser_jobs_poll_status(UUID, INTEGER)
    TO service_role;
