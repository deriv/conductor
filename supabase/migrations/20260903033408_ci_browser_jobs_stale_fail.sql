-- Fail queue-backed CI browser jobs when conductor-server cannot claim or
-- heartbeat them. The GitHub Actions client polls this RPC so a missing or
-- crashed worker surfaces as status=failed within the stale window instead of
-- hanging until the workflow timeout.
--
-- updated_at is the heartbeat: claim_next and the worker's heartbeat path
-- bump it while the job is alive. A graceful redeploy marks running jobs
-- failed immediately via the Python store; this RPC covers crash/outage.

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
    WHERE id = p_job_id
    FOR UPDATE;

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
    END IF;

    RETURN v_row;
END;
$$;

GRANT EXECUTE ON FUNCTION public.ci_browser_jobs_poll_status(UUID, INTEGER)
    TO service_role;

CREATE INDEX IF NOT EXISTS ci_browser_jobs_running_updated_idx
    ON public.ci_browser_jobs (updated_at)
    WHERE status = 'running';
