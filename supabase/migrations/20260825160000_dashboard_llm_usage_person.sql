-- Faster person resolution: only join sessions for Slack thread-* rows.

DROP FUNCTION IF EXISTS public.dashboard_llm_usage_agg(timestamptz, timestamptz);

CREATE OR REPLACE FUNCTION public.dashboard_llm_usage_agg(
    p_from timestamptz DEFAULT NULL,
    p_to   timestamptz DEFAULT NULL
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
    )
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
    GROUP BY 1, 2, 3, 5, 6;
END;
$$;

COMMENT ON FUNCTION public.dashboard_llm_usage_agg(timestamptz, timestamptz) IS
    'Cost usage agg; person from session auth_context for Slack thread-* rows';

GRANT EXECUTE ON FUNCTION public.dashboard_llm_usage_agg(timestamptz, timestamptz)
    TO service_role;
