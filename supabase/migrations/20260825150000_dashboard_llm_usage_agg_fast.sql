-- Faster Cost usage agg: drop session grain (was exploding groups),
-- and raise statement_timeout for PostgREST's short default (~8s).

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
    SELECT
        (m.timestamp AT TIME ZONE 'UTC')::date AS occurred_day,
        coalesce(
            nullif(m.message_data->>'model_version', ''),
            nullif(m.message_data->>'model', ''),
            'unknown'
        ) AS model,
        m.user_email,
        -- ponytail: session-level grain timed out via PostgREST; day+user+app is enough for Cost.
        ''::text AS session_id,
        m.app_name,
        count(*)::bigint AS turns,
        sum(
            greatest(
                coalesce((um.usage->>'prompt_token_count')::bigint, 0)
                - coalesce((um.usage->>'cached_content_token_count')::bigint, 0),
                0
            )
        )::bigint AS input_tokens,
        sum(
            coalesce((um.usage->>'cached_content_token_count')::bigint, 0)
        )::bigint AS cached_input_tokens,
        sum(
            coalesce(
                (um.usage->'cache_tokens_details'->>'cache_write_tokens')::bigint,
                (um.usage->>'cache_creation_input_token_count')::bigint,
                0
            )
        )::bigint AS cache_write_tokens,
        sum(
            coalesce((um.usage->>'candidates_token_count')::bigint, 0)
        )::bigint AS output_tokens
    FROM public.storage_messages AS m
    CROSS JOIN LATERAL (
        SELECT m.message_data->'usage_metadata' AS usage
    ) AS um
    WHERE um.usage->>'prompt_token_count' IS NOT NULL
      AND (p_from IS NULL OR m.timestamp >= p_from)
      AND (p_to IS NULL OR m.timestamp < p_to)
    GROUP BY 1, 2, 3, 5;
END;
$$;

COMMENT ON FUNCTION public.dashboard_llm_usage_agg(timestamptz, timestamptz) IS
    'Cost dashboard: day/model/user/app token aggregates from storage_messages (cache included)';

GRANT EXECUTE ON FUNCTION public.dashboard_llm_usage_agg(timestamptz, timestamptz)
    TO service_role;
