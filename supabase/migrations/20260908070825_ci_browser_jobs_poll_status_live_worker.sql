-- Do not fail a pending job as "poller unavailable" while conductor-server is
-- still heartbeating other ci_browser_jobs. Job a5c2d791 (and 13 siblings
-- at 06:21–06:23 UTC) stayed pending for 60s and were stale-failed even
-- though dozens of running rows had fresh updated_at — the worker was busy,
-- not dead. The client already has its own timeout_s for queue wait.
-- A pending row is only abandoned when no running job has heartbeated
-- inside the stale window.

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
    v_worker_live BOOLEAN;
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
        SELECT EXISTS (
            SELECT 1
            FROM public.ci_browser_jobs
            WHERE status = 'running'
              AND updated_at >= now() - v_stale_after
        ) INTO v_worker_live;
        IF NOT v_worker_live THEN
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
