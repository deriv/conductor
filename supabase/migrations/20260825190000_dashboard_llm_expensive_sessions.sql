-- Top expensive LLM sessions for Cost page (wall-clock time + session_id for
-- /conversations/$sessionId links). Session×model grain so pricing stays accurate.

DROP FUNCTION IF EXISTS public.dashboard_llm_expensive_sessions(timestamptz, timestamptz, integer);

CREATE OR REPLACE FUNCTION public.dashboard_llm_expensive_sessions(
    p_from  timestamptz DEFAULT NULL,
    p_to    timestamptz DEFAULT NULL,
    p_limit integer     DEFAULT 50
)
RETURNS TABLE (
    session_id           text,
    user_email           text,
    app_name             text,
    person               text,
    occurred_at          timestamptz,
    model                text,
    turns                bigint,
    input_tokens         bigint,
    cached_input_tokens  bigint,
    cache_write_tokens   bigint,
    output_tokens        bigint,
    total_tokens         bigint
)
LANGUAGE plpgsql
STABLE
SET statement_timeout TO '60s'
AS $$
DECLARE
    v_limit integer := least(greatest(coalesce(p_limit, 50), 1), 100);
BEGIN
    RETURN QUERY
    WITH usage_rows AS (
        SELECT
            m.timestamp,
            m.user_email,
            m.session_id,
            m.app_name,
            coalesce(
                nullif(m.message_data->>'model_version', ''),
                nullif(m.message_data->>'model', ''),
                'unknown'
            ) AS model,
            m.message_data->'usage_metadata' AS usage
        FROM public.storage_messages AS m
        WHERE (m.message_data->'usage_metadata'->>'prompt_token_count') IS NOT NULL
          AND m.session_id IS NOT NULL
          AND m.session_id <> ''
          AND (p_from IS NULL OR m.timestamp >= p_from)
          AND (p_to IS NULL OR m.timestamp < p_to)
    ),
    per_session_model AS (
        SELECT
            u.session_id,
            (array_agg(u.user_email ORDER BY u.timestamp DESC))[1] AS user_email,
            (array_agg(u.app_name ORDER BY u.timestamp DESC))[1] AS app_name,
            max(u.timestamp) AS occurred_at,
            u.model,
            count(*)::bigint AS turns,
            sum(
                greatest(
                    coalesce((u.usage->>'prompt_token_count')::bigint, 0)
                    - coalesce((u.usage->>'cached_content_token_count')::bigint, 0),
                    0
                )
            )::bigint AS input_tokens,
            sum(
                coalesce((u.usage->>'cached_content_token_count')::bigint, 0)
            )::bigint AS cached_input_tokens,
            sum(
                coalesce(
                    (u.usage->'cache_tokens_details'->>'cache_write_tokens')::bigint,
                    (u.usage->>'cache_creation_input_token_count')::bigint,
                    0
                )
            )::bigint AS cache_write_tokens,
            sum(
                coalesce((u.usage->>'candidates_token_count')::bigint, 0)
            )::bigint AS output_tokens
        FROM usage_rows AS u
        GROUP BY u.session_id, u.model
    ),
    session_totals AS (
        SELECT
            p.session_id,
            sum(
                p.input_tokens
                + p.cached_input_tokens
                + p.cache_write_tokens
                + p.output_tokens
            )::bigint AS total_tokens
        FROM per_session_model AS p
        GROUP BY p.session_id
        ORDER BY 2 DESC
        LIMIT v_limit
    )
    SELECT
        p.session_id,
        p.user_email,
        p.app_name,
        CASE
            WHEN p.user_email ~* '^[^@\s]+@[^@\s]+\.[^@\s]+$' THEN p.user_email
            WHEN p.user_email LIKE 'github-actions-%' THEN
                nullif(substr(p.user_email, length('github-actions-') + 1), '')
            WHEN p.user_email LIKE 'cron:%' THEN 'cron'
            WHEN p.user_email LIKE 'ci-browser-job-%' THEN 'ci-browser'
            WHEN p.user_email LIKE 'thread-%' THEN 'slack-thread (unknown user)'
            ELSE p.user_email
        END AS person,
        p.occurred_at,
        p.model,
        p.turns,
        p.input_tokens,
        p.cached_input_tokens,
        p.cache_write_tokens,
        p.output_tokens,
        (
            p.input_tokens
            + p.cached_input_tokens
            + p.cache_write_tokens
            + p.output_tokens
        ) AS total_tokens
    FROM per_session_model AS p
    INNER JOIN session_totals AS t ON t.session_id = p.session_id
    ORDER BY t.total_tokens DESC, p.session_id, p.model;
END;
$$;

COMMENT ON FUNCTION public.dashboard_llm_expensive_sessions(timestamptz, timestamptz, integer) IS
    'Top LLM sessions by token volume (session×model) for Cost expensive-runs.';

GRANT EXECUTE ON FUNCTION public.dashboard_llm_expensive_sessions(timestamptz, timestamptz, integer)
    TO service_role;
