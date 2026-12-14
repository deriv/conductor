-- Durable LLM usage ledger for Cost dashboard.
-- Survives session deletion; stores billing/attribution only (no prompts/outputs).

CREATE TABLE IF NOT EXISTS public.llm_usage_events (
    id                      uuid           PRIMARY KEY DEFAULT gen_random_uuid(),
    occurred_at             timestamptz    NOT NULL,
    origin                  text           NOT NULL,
    external_id             text           NOT NULL,
    model                   text           NOT NULL,
    input_tokens            bigint         NOT NULL DEFAULT 0
        CHECK (input_tokens >= 0),
    cached_input_tokens     bigint         NOT NULL DEFAULT 0
        CHECK (cached_input_tokens >= 0),
    cache_write_tokens      bigint         NOT NULL DEFAULT 0
        CHECK (cache_write_tokens >= 0),
    output_tokens           bigint         NOT NULL DEFAULT 0
        CHECK (output_tokens >= 0),
    cost_usd                numeric(18, 8) NULL
        CHECK (cost_usd IS NULL OR cost_usd >= 0),
    app_name                text,
    session_id              text,
    user_email              text,
    person                  text,
    cost_source             text,
    workflow                text,
    job_id                  text,
    entrypoint              text,
    created_at              timestamptz    NOT NULL DEFAULT now(),
    CONSTRAINT llm_usage_events_origin_external_id_key UNIQUE (origin, external_id)
);

CREATE INDEX IF NOT EXISTS idx_llm_usage_events_occurred_at
    ON public.llm_usage_events (occurred_at DESC);

CREATE INDEX IF NOT EXISTS idx_llm_usage_events_model_occurred
    ON public.llm_usage_events (model, occurred_at DESC);

CREATE INDEX IF NOT EXISTS idx_llm_usage_events_session_occurred
    ON public.llm_usage_events (session_id, occurred_at DESC)
    WHERE session_id IS NOT NULL AND session_id <> '';

CREATE INDEX IF NOT EXISTS idx_llm_usage_events_app_occurred
    ON public.llm_usage_events (app_name, occurred_at DESC)
    WHERE app_name IS NOT NULL AND app_name <> '';

ALTER TABLE public.llm_usage_events ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS service_role_full_access ON public.llm_usage_events;
CREATE POLICY service_role_full_access ON public.llm_usage_events
    FOR ALL
    TO service_role
    USING (true)
    WITH CHECK (true);

GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.llm_usage_events TO service_role;

COMMENT ON TABLE public.llm_usage_events IS
    'Append-only LLM usage ledger for Cost (tokens + optional provider cost).';

-- Backfill from ADK message usage without coupling ledger retention to sessions.
INSERT INTO public.llm_usage_events AS e (
    occurred_at,
    origin,
    external_id,
    model,
    input_tokens,
    cached_input_tokens,
    cache_write_tokens,
    output_tokens,
    cost_usd,
    app_name,
    session_id,
    user_email,
    person,
    cost_source,
    workflow,
    job_id,
    entrypoint
)
SELECT
    m.timestamp AS occurred_at,
    'backfill'::text AS origin,
    m.id::text AS external_id,
    coalesce(
        nullif(m.message_data->>'model_version', ''),
        nullif(m.message_data->>'model', ''),
        'unknown'
    ) AS model,
    greatest(
        coalesce((m.message_data->'usage_metadata'->>'prompt_token_count')::bigint, 0)
        - greatest(
            coalesce((m.message_data->'usage_metadata'->>'cached_content_token_count')::bigint, 0),
            coalesce((m.message_data->'usage_metadata'->>'cache_read_input_tokens')::bigint, 0),
            coalesce((m.message_data->'usage_metadata'->>'prompt_cache_hit_tokens')::bigint, 0),
            coalesce((m.message_data->'usage_metadata'->'prompt_tokens_details'->>'cached_tokens')::bigint, 0)
          )
        - greatest(
            coalesce((m.message_data->'usage_metadata'->'cache_tokens_details'->>'cache_write_tokens')::bigint, 0),
            coalesce((m.message_data->'usage_metadata'->>'cache_creation_input_token_count')::bigint, 0),
            coalesce((m.message_data->'usage_metadata'->>'cache_creation_input_tokens')::bigint, 0),
            coalesce((m.message_data->'usage_metadata'->>'prompt_cache_creation_tokens')::bigint, 0),
            coalesce((m.message_data->'usage_metadata'->'prompt_tokens_details'->>'cache_creation_tokens')::bigint, 0)
          ),
        0
    ) AS input_tokens,
    greatest(
        coalesce((m.message_data->'usage_metadata'->>'cached_content_token_count')::bigint, 0),
        coalesce((m.message_data->'usage_metadata'->>'cache_read_input_tokens')::bigint, 0),
        coalesce((m.message_data->'usage_metadata'->>'prompt_cache_hit_tokens')::bigint, 0),
        coalesce((m.message_data->'usage_metadata'->'prompt_tokens_details'->>'cached_tokens')::bigint, 0)
    ) AS cached_input_tokens,
    greatest(
        coalesce((m.message_data->'usage_metadata'->'cache_tokens_details'->>'cache_write_tokens')::bigint, 0),
        coalesce((m.message_data->'usage_metadata'->>'cache_creation_input_token_count')::bigint, 0),
        coalesce((m.message_data->'usage_metadata'->>'cache_creation_input_tokens')::bigint, 0),
        coalesce((m.message_data->'usage_metadata'->>'prompt_cache_creation_tokens')::bigint, 0),
        coalesce((m.message_data->'usage_metadata'->'prompt_tokens_details'->>'cache_creation_tokens')::bigint, 0)
    ) AS cache_write_tokens,
    coalesce((m.message_data->'usage_metadata'->>'candidates_token_count')::bigint, 0)
        AS output_tokens,
    NULL::numeric AS cost_usd,
    m.app_name,
    m.session_id,
    m.user_email,
    CASE
        WHEN m.user_email ~* '^[^@\s]+@[^@\s]+\.[^@\s]+$' THEN m.user_email
        WHEN m.user_email LIKE 'github-actions-%' THEN
            nullif(substr(m.user_email, length('github-actions-') + 1), '')
        WHEN m.user_email LIKE 'cron:%' THEN 'cron'
        WHEN m.user_email LIKE 'ci-browser-job-%' THEN 'ci-browser'
        WHEN m.user_email LIKE 'thread-%' THEN 'Unattributed'
        ELSE coalesce(nullif(m.user_email, ''), 'Unattributed')
    END AS person,
    CASE
        WHEN m.user_email LIKE 'cron:%' THEN 'cron'
        WHEN m.user_email LIKE 'ci-browser-job-%' THEN 'ci_browser'
        WHEN m.user_email LIKE 'github-actions-%' THEN 'github_actions'
        WHEN m.user_email LIKE 'thread-%' OR m.user_email ~* '@' THEN 'slack'
        ELSE 'other'
    END AS cost_source,
    CASE
        WHEN m.user_email LIKE 'github-actions-%' OR m.user_email LIKE 'ci-browser-job-%'
            THEN coalesce(nullif(m.app_name, ''), 'Unattributed')
        ELSE NULL
    END AS workflow,
    CASE
        WHEN m.user_email LIKE 'cron:%' THEN
            nullif(split_part(substr(m.user_email, length('cron:') + 1), ':', 1), '')
        ELSE NULL
    END AS job_id,
    'storage_messages'::text AS entrypoint
FROM public.storage_messages AS m
WHERE (m.message_data->'usage_metadata'->>'prompt_token_count') IS NOT NULL
  AND m.id IS NOT NULL
ON CONFLICT (origin, external_id) DO NOTHING;
