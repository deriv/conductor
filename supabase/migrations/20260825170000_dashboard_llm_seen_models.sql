-- Distinct models seen in usage (for Settings rates). Cheaper than full usage agg.

CREATE OR REPLACE FUNCTION public.dashboard_llm_seen_models(
    p_from timestamptz DEFAULT NULL
)
RETURNS TABLE (model text)
LANGUAGE sql
STABLE
SET statement_timeout TO '30s'
AS $$
    SELECT DISTINCT
        coalesce(
            nullif(m.message_data->>'model_version', ''),
            nullif(m.message_data->>'model', ''),
            'unknown'
        ) AS model
    FROM public.storage_messages AS m
    WHERE (m.message_data->'usage_metadata'->>'prompt_token_count') IS NOT NULL
      AND (p_from IS NULL OR m.timestamp >= p_from);
$$;

COMMENT ON FUNCTION public.dashboard_llm_seen_models(timestamptz) IS
    'Distinct LLM model ids from storage_messages usage_metadata (Settings rates)';

GRANT EXECUTE ON FUNCTION public.dashboard_llm_seen_models(timestamptz)
    TO service_role;
