-- Fire-and-forget CI: GitHub Actions submits a row and exits. conductor-server
-- owns agent status. dashboard JSON tells the poller which builder stage /
-- GitHub check to update. Reap stale pending jobs here — GHA no longer calls
-- ci_browser_jobs_poll_status, so unclaimed rows would otherwise sit forever.

ALTER TABLE public.ci_browser_jobs
    ADD COLUMN IF NOT EXISTS dashboard JSONB NOT NULL DEFAULT '{}'::jsonb;

CREATE OR REPLACE FUNCTION public.ci_browser_jobs_reap_stale(
    p_stale_after_seconds INTEGER DEFAULT 60
)
RETURNS SETOF public.ci_browser_jobs
LANGUAGE plpgsql
AS $$
DECLARE
    v_stale_after INTERVAL;
    v_worker_live BOOLEAN;
BEGIN
    IF p_stale_after_seconds IS NULL OR p_stale_after_seconds < 1 THEN
        RAISE EXCEPTION 'p_stale_after_seconds must be >= 1';
    END IF;
    v_stale_after := make_interval(secs => p_stale_after_seconds);

    SELECT EXISTS (
        SELECT 1
        FROM public.ci_browser_jobs
        WHERE status = 'running'
          AND updated_at >= now() - v_stale_after
    ) INTO v_worker_live;

    RETURN QUERY
    UPDATE public.ci_browser_jobs
    SET
        status = 'failed',
        result_text = 'Timed out waiting for conductor-server to claim the job '
            || '(poller unavailable for '
            || p_stale_after_seconds::text
            || 's).',
        updated_at = now()
    WHERE status = 'pending'
      AND created_at < now() - v_stale_after
      AND NOT v_worker_live
    RETURNING *;

    RETURN QUERY
    UPDATE public.ci_browser_jobs
    SET
        status = CASE
            WHEN session_id IS NOT NULL AND user_id IS NOT NULL THEN 'interrupted'
            ELSE 'failed'
        END,
        result_text = CASE
            WHEN session_id IS NOT NULL AND user_id IS NOT NULL THEN result_text
            ELSE 'conductor-server stopped heartbeating this job (worker lost for '
                || p_stale_after_seconds::text
                || 's).'
        END,
        updated_at = now()
    WHERE status = 'running'
      AND updated_at < now() - v_stale_after
    RETURNING *;
END;
$$;

GRANT EXECUTE ON FUNCTION public.ci_browser_jobs_reap_stale(INTEGER) TO service_role;
