-- Preserve LiteLLM cache reads/writes when pricing Cost dashboard usage.
-- prompt_token_count includes cache reads and writes, so both must be removed
-- from uncached input before applying their distinct rates.

CREATE OR REPLACE FUNCTION public.dashboard_llm_usage_agg(
    p_from   timestamptz DEFAULT NULL,
    p_to     timestamptz DEFAULT NULL,
    p_offset integer     DEFAULT 0,
    p_limit  integer     DEFAULT 1000,
    p_q      text        DEFAULT NULL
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
    output_tokens        bigint,
    match_capped         boolean
)
LANGUAGE plpgsql
STABLE
SET statement_timeout TO '60s'
AS $$
DECLARE
    v_offset integer := greatest(coalesce(p_offset, 0), 0);
    v_limit integer := least(greatest(coalesce(p_limit, 1000), 1), 1000);
    v_apply_filter boolean := false;
    v_q text := NULL;
    v_session_ids text[] := NULL;
    v_matched text[] := NULL;
    v_capped boolean := false;
BEGIN
    IF p_q IS NOT NULL AND length(trim(both FROM p_q)) > 0 THEN
        v_apply_filter := true;
        v_q := regexp_replace(trim(both FROM p_q), '[%_]', '', 'g');
        IF v_q IS NULL OR char_length(v_q) < 3 OR char_length(v_q) > 80 THEN
            v_session_ids := ARRAY[]::text[];
        ELSE
            SELECT coalesce(array_agg(s.session_id), ARRAY[]::text[])
            INTO v_matched
            FROM (
                SELECT DISTINCT m.session_id
                FROM public.storage_messages AS m
                WHERE m.message_data->>'author' = 'user'
                  AND m.session_id IS NOT NULL
                  AND m.session_id <> ''
                  AND (p_from IS NULL OR m.timestamp >= p_from)
                  AND (p_to IS NULL OR m.timestamp < p_to)
                  AND position(
                        lower(v_q) IN lower(
                            coalesce(
                                nullif(m.message_data->'content'->'parts'->0->>'text', ''),
                                nullif(m.message_data->>'text', ''),
                                nullif(m.message_data->'parts'->0->>'text', ''),
                                ''
                            )
                        )
                    ) > 0
                LIMIT 2001
            ) AS s;
            v_capped := coalesce(array_length(v_matched, 1), 0) > 2000;
            v_session_ids := coalesce(v_matched[1:2000], ARRAY[]::text[]);
        END IF;
    END IF;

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
          AND (NOT v_apply_filter OR m.session_id = ANY (v_session_ids))
    ),
    tokenized AS (
        SELECT
            u.*,
            greatest(
                coalesce((u.usage->>'cached_content_token_count')::bigint, 0),
                coalesce((u.usage->>'cache_read_input_tokens')::bigint, 0),
                coalesce((u.usage->>'prompt_cache_hit_tokens')::bigint, 0),
                coalesce((u.usage->'prompt_tokens_details'->>'cached_tokens')::bigint, 0)
            ) AS cache_read,
            greatest(
                coalesce((u.usage->'cache_tokens_details'->>'cache_write_tokens')::bigint, 0),
                coalesce((u.usage->>'cache_creation_input_token_count')::bigint, 0),
                coalesce((u.usage->>'cache_creation_input_tokens')::bigint, 0),
                coalesce((u.usage->>'prompt_cache_creation_tokens')::bigint, 0),
                coalesce((u.usage->'prompt_tokens_details'->>'cache_creation_tokens')::bigint, 0)
            ) AS cache_write
        FROM usage_rows AS u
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
              FROM tokenized u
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
            sum(greatest(
                coalesce((u.usage->>'prompt_token_count')::bigint, 0)
                - u.cache_read
                - u.cache_write,
                0
            ))::bigint AS input_tokens,
            sum(u.cache_read)::bigint AS cached_input_tokens,
            sum(u.cache_write)::bigint AS cache_write_tokens,
            sum(coalesce((u.usage->>'candidates_token_count')::bigint, 0))::bigint
                AS output_tokens
        FROM tokenized AS u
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
        a.output_tokens,
        v_capped AS match_capped
    FROM aggregated AS a
    ORDER BY a.occurred_day, a.user_email, a.app_name, a.model, a.person
    OFFSET v_offset
    LIMIT v_limit;
END;
$$;

COMMENT ON FUNCTION public.dashboard_llm_usage_agg(timestamptz, timestamptz, integer, integer, text) IS
    'Cost usage agg with LiteLLM cache accounting and optional message filter.';

GRANT EXECUTE ON FUNCTION public.dashboard_llm_usage_agg(timestamptz, timestamptz, integer, integer, text)
    TO service_role;

CREATE OR REPLACE FUNCTION public.dashboard_llm_expensive_sessions(
    p_from  timestamptz DEFAULT NULL,
    p_to    timestamptz DEFAULT NULL,
    p_limit integer     DEFAULT 50,
    p_q     text        DEFAULT NULL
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
    total_tokens         bigint,
    match_capped         boolean
)
LANGUAGE plpgsql
STABLE
SET statement_timeout TO '60s'
AS $$
DECLARE
    v_limit integer := least(greatest(coalesce(p_limit, 50), 1), 100);
    v_apply_filter boolean := false;
    v_q text := NULL;
    v_session_ids text[] := NULL;
    v_matched text[] := NULL;
    v_capped boolean := false;
BEGIN
    IF p_q IS NOT NULL AND length(trim(both FROM p_q)) > 0 THEN
        v_apply_filter := true;
        v_q := regexp_replace(trim(both FROM p_q), '[%_]', '', 'g');
        IF v_q IS NULL OR char_length(v_q) < 3 OR char_length(v_q) > 80 THEN
            v_session_ids := ARRAY[]::text[];
        ELSE
            SELECT coalesce(array_agg(s.session_id), ARRAY[]::text[])
            INTO v_matched
            FROM (
                SELECT DISTINCT m.session_id
                FROM public.storage_messages AS m
                WHERE m.message_data->>'author' = 'user'
                  AND m.session_id IS NOT NULL
                  AND m.session_id <> ''
                  AND (p_from IS NULL OR m.timestamp >= p_from)
                  AND (p_to IS NULL OR m.timestamp < p_to)
                  AND position(
                        lower(v_q) IN lower(
                            coalesce(
                                nullif(m.message_data->'content'->'parts'->0->>'text', ''),
                                nullif(m.message_data->>'text', ''),
                                nullif(m.message_data->'parts'->0->>'text', ''),
                                ''
                            )
                        )
                    ) > 0
                LIMIT 2001
            ) AS s;
            v_capped := coalesce(array_length(v_matched, 1), 0) > 2000;
            v_session_ids := coalesce(v_matched[1:2000], ARRAY[]::text[]);
        END IF;
    END IF;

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
          AND (NOT v_apply_filter OR m.session_id = ANY (v_session_ids))
    ),
    tokenized AS (
        SELECT
            u.*,
            greatest(
                coalesce((u.usage->>'cached_content_token_count')::bigint, 0),
                coalesce((u.usage->>'cache_read_input_tokens')::bigint, 0),
                coalesce((u.usage->>'prompt_cache_hit_tokens')::bigint, 0),
                coalesce((u.usage->'prompt_tokens_details'->>'cached_tokens')::bigint, 0)
            ) AS cache_read,
            greatest(
                coalesce((u.usage->'cache_tokens_details'->>'cache_write_tokens')::bigint, 0),
                coalesce((u.usage->>'cache_creation_input_token_count')::bigint, 0),
                coalesce((u.usage->>'cache_creation_input_tokens')::bigint, 0),
                coalesce((u.usage->>'prompt_cache_creation_tokens')::bigint, 0),
                coalesce((u.usage->'prompt_tokens_details'->>'cache_creation_tokens')::bigint, 0)
            ) AS cache_write
        FROM usage_rows AS u
    ),
    per_session_model AS (
        SELECT
            u.session_id,
            (array_agg(u.user_email ORDER BY u.timestamp DESC))[1] AS user_email,
            (array_agg(u.app_name ORDER BY u.timestamp DESC))[1] AS app_name,
            max(u.timestamp) AS occurred_at,
            u.model,
            count(*)::bigint AS turns,
            sum(greatest(
                coalesce((u.usage->>'prompt_token_count')::bigint, 0)
                - u.cache_read
                - u.cache_write,
                0
            ))::bigint AS input_tokens,
            sum(u.cache_read)::bigint AS cached_input_tokens,
            sum(u.cache_write)::bigint AS cache_write_tokens,
            sum(coalesce((u.usage->>'candidates_token_count')::bigint, 0))::bigint
                AS output_tokens
        FROM tokenized AS u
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
        ) AS total_tokens,
        v_capped AS match_capped
    FROM per_session_model AS p
    INNER JOIN session_totals AS t ON t.session_id = p.session_id
    ORDER BY t.total_tokens DESC, p.session_id, p.model;
END;
$$;

COMMENT ON FUNCTION public.dashboard_llm_expensive_sessions(timestamptz, timestamptz, integer, text) IS
    'Top LLM sessions with LiteLLM cache accounting and optional message filter.';

GRANT EXECUTE ON FUNCTION public.dashboard_llm_expensive_sessions(timestamptz, timestamptz, integer, text)
    TO service_role;
