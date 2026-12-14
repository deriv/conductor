-- Rolling-deploy resume: a stale running heartbeat is a lost worker, not a
-- terminal CI failure. Jobs with a persisted ADK session are released as
-- interrupted so the new conductor-server replica can claim and continue them.
-- GitHub Actions keeps polling (interrupted is not completed/failed).
--
-- Jobs with no session still fail — there is nothing to continue (see
-- in-flight-turn-resume: "Continue requires a valid persisted session").
-- Pending rows still fail when no worker is live (nothing to resume).
--
-- claim_next also adopts stale running rows that already have a session, so
-- the new poller does not wait for the next GitHub Actions poll to release
-- them. The 60s window matches ci_browser_jobs_poll_status / STALE_AFTER_SECONDS.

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
        IF v_row.session_id IS NOT NULL AND v_row.user_id IS NOT NULL THEN
            UPDATE public.ci_browser_jobs
            SET
                status = 'interrupted',
                updated_at = now()
            WHERE id = p_job_id
              AND status = 'running'
            RETURNING * INTO v_row;
        ELSE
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
       OR (
           status = 'running'
           AND session_id IS NOT NULL
           AND user_id IS NOT NULL
           AND updated_at < now() - interval '60 seconds'
       )
    ORDER BY
        CASE
            WHEN status = 'interrupted' THEN 0
            WHEN status = 'running' THEN 0
            ELSE 1
        END,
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
