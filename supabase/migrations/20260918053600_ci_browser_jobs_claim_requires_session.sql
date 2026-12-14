-- Interrupted rows with no ADK session cannot be resumed. claim_next used to
-- adopt them, rewrite status to running, and the poller treated that as a
-- fresh job (new session + original prompt replay). Fail those rows instead.
--
-- poll_status / reap_stale fail them so GHA does not wait an hour on
-- non-terminal interrupted, and the poller can finalize GitHub/Builder.

UPDATE public.ci_browser_jobs
SET
    status = 'failed',
    result_text = 'Interrupted before a session was saved.',
    updated_at = now()
WHERE status = 'interrupted'
  AND (session_id IS NULL OR user_id IS NULL);

CREATE OR REPLACE FUNCTION public.ci_browser_jobs_claim_next()
RETURNS public.ci_browser_jobs
LANGUAGE plpgsql
AS $$
DECLARE
    v_row public.ci_browser_jobs%ROWTYPE;
BEGIN
    SELECT * INTO v_row
    FROM public.ci_browser_jobs
    WHERE status = 'pending'
       OR (
           status = 'interrupted'
           AND session_id IS NOT NULL
           AND user_id IS NOT NULL
       )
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
    ELSIF v_row.status = 'interrupted'
          AND (v_row.session_id IS NULL OR v_row.user_id IS NULL) THEN
        UPDATE public.ci_browser_jobs
        SET
            status = 'failed',
            result_text = 'Interrupted before a session was saved.',
            updated_at = now()
        WHERE id = p_job_id
          AND status = 'interrupted'
          AND (session_id IS NULL OR user_id IS NULL)
        RETURNING * INTO v_row;
        IF NOT FOUND THEN
            SELECT * INTO v_row
            FROM public.ci_browser_jobs
            WHERE id = p_job_id;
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

    RETURN QUERY
    UPDATE public.ci_browser_jobs
    SET
        status = 'failed',
        result_text = 'Interrupted before a session was saved.',
        updated_at = now()
    WHERE status = 'interrupted'
      AND (session_id IS NULL OR user_id IS NULL)
    RETURNING *;
END;
$$;

GRANT EXECUTE ON FUNCTION public.ci_browser_jobs_reap_stale(INTEGER) TO service_role;
