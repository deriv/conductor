-- Paginate usage agg: PostgREST max_rows=1000 silently truncates larger windows
-- (cron spend dropped on 90d / all-time). Stable ORDER BY + limit/offset.

DROP FUNCTION IF EXISTS public.dashboard_llm_usage_agg(timestamptz, timestamptz);
DROP FUNCTION IF EXISTS public.dashboard_llm_usage_agg(timestamptz, timestamptz, integer, integer);

CREATE OR REPLACE FUNCTION public.dashboard_llm_usage_agg(
    p_from   timestamptz DEFAULT NULL,
    p_to     timestamptz DEFAULT NULL,
    p_offset integer     DEFAULT 0,
    p_limit  integer     DEFAULT 1000
)
RETURNS TABLE (
    occurred_day         date,
    model                text,
    user_email           text,
    session_id           text,
    app_name             text,
    person               text,
    turns                bigint,
    input_tokens         bigint,
    cached_input_tokens  bigint,
    cache_write_tokens   bigint,
    output_tokens        bigint
)
LANGUAGE plpgsql
STABLE
SET statement_timeout TO '60s'
AS $$
DECLARE
    v_offset integer := greatest(coalesce(p_offset, 0), 0);
    -- Cap page size to PostgREST max_rows so one page is never truncated mid-response.
    v_limit  integer := least(greatest(coalesce(p_limit, 1000), 1), 1000);
BEGIN
    RETURN QUERY
    WITH usage_rows AS (
        SELECT
            m.timestamp,
            m.user_email,
            m.session_id,
            m.app_name,
            m.message_data,
            m.message_data->'usage_metadata' AS usage
        FROM public.storage_messages AS m
        WHERE (m.message_data->'usage_metadata'->>'prompt_token_count') IS NOT NULL
          AND (p_from IS NULL OR m.timestamp >= p_from)
          AND (p_to IS NULL OR m.timestamp < p_to)
    ),
    thread_persons AS (
        SELECT
            s.app_name,
            s.user_email,
            s.id AS session_id,
            nullif(trim(s.state->'auth_context'->>'user_email'), '') AS person
        FROM public.storage_sessions AS s
        WHERE s.user_email LIKE 'thread-%'
          AND EXISTS (
              SELECT 1
              FROM usage_rows u
              WHERE u.user_email = s.user_email
                AND u.app_name = s.app_name
                AND u.session_id = s.id
          )
    ),
    aggregated AS (
        SELECT
            (u.timestamp AT TIME ZONE 'UTC')::date AS occurred_day,
            coalesce(
                nullif(u.message_data->>'model_version', ''),
                nullif(u.message_data->>'model', ''),
                'unknown'
            ) AS model,
            u.user_email,
            ''::text AS session_id,
            u.app_name,
            coalesce(
                tp.person,
                CASE
                    WHEN u.user_email ~* '^[^@\s]+@[^@\s]+\.[^@\s]+$' THEN u.user_email
                    WHEN u.user_email LIKE 'github-actions-%' THEN
                        nullif(substr(u.user_email, length('github-actions-') + 1), '')
                    WHEN u.user_email LIKE 'cron:%' THEN 'cron'
                    WHEN u.user_email LIKE 'ci-browser-job-%' THEN 'ci-browser'
                    WHEN u.user_email LIKE 'thread-%' THEN 'slack-thread (unknown user)'
                    ELSE u.user_email
                END
            ) AS person,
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
        LEFT JOIN thread_persons AS tp
          ON tp.app_name = u.app_name
         AND tp.user_email = u.user_email
         AND tp.session_id = u.session_id
        GROUP BY 1, 2, 3, 5, 6
    )
    SELECT
        a.occurred_day,
        a.model,
        a.user_email,
        a.session_id,
        a.app_name,
        a.person,
        a.turns,
        a.input_tokens,
        a.cached_input_tokens,
        a.cache_write_tokens,
        a.output_tokens
    FROM aggregated AS a
    ORDER BY a.occurred_day, a.user_email, a.app_name, a.model, a.person
    OFFSET v_offset
    LIMIT v_limit;
END;
$$;

COMMENT ON FUNCTION public.dashboard_llm_usage_agg(timestamptz, timestamptz, integer, integer) IS
    'Cost usage agg with stable pagination (PostgREST max_rows safe).';

GRANT EXECUTE ON FUNCTION public.dashboard_llm_usage_agg(timestamptz, timestamptz, integer, integer)
    TO service_role;
