-- Aggregated LLM usage from ADK storage_messages for the Cost dashboard.
-- Avoids Langfuse rate limits; includes cache-read tokens from usage_metadata.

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
LANGUAGE sql
STABLE
AS $$
    SELECT
        (m.timestamp AT TIME ZONE 'UTC')::date AS occurred_day,
        coalesce(
            nullif(m.message_data->>'model_version', ''),
            nullif(m.message_data->>'model', ''),
            'unknown'
        ) AS model,
        m.user_email,
        m.session_id,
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
    GROUP BY 1, 2, 3, 4, 5;
$$;

COMMENT ON FUNCTION public.dashboard_llm_usage_agg(timestamptz, timestamptz) IS
    'Cost dashboard: aggregate prompt/cache/output tokens from storage_messages.usage_metadata';

GRANT EXECUTE ON FUNCTION public.dashboard_llm_usage_agg(timestamptz, timestamptz)
    TO service_role;

-- Speeds range scans for messages that carry usage metadata.
CREATE INDEX IF NOT EXISTS idx_storage_messages_usage_timestamp
    ON public.storage_messages (timestamp DESC)
    WHERE (message_data->'usage_metadata'->>'prompt_token_count') IS NOT NULL;
