-- Cost by repository: persist canonical owner/repo on the ledger and
-- GROUP BY it in Cost RPCs so two repos cannot merge in Postgres.

ALTER TABLE public.llm_usage_events
    ADD COLUMN IF NOT EXISTS repository text;

CREATE INDEX IF NOT EXISTS idx_llm_usage_events_repository_occurred
    ON public.llm_usage_events (repository, occurred_at DESC)
    WHERE repository IS NOT NULL AND repository <> '';

-- Talk-to-PR session ids are owner/repo#<number>. No GHA historical backfill.
UPDATE public.llm_usage_events
SET repository = lower(substring(session_id FROM '^([^/]+/[^/#]+)'))
WHERE repository IS NULL
  AND origin = 'dashboard'
  AND coalesce(app_name, '') = 'talk-to-pr'
  AND session_id ~ '^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+#[0-9]+$';

DROP FUNCTION IF EXISTS public.dashboard_llm_usage_agg(timestamptz, timestamptz, integer, integer, text);
DROP FUNCTION IF EXISTS public.dashboard_llm_expensive_sessions(timestamptz, timestamptz, integer, text);

CREATE OR REPLACE FUNCTION public.dashboard_llm_usage_agg(
    p_from   timestamptz DEFAULT NULL,
    p_to     timestamptz DEFAULT NULL,
    p_offset integer     DEFAULT 0,
    p_limit  integer     DEFAULT 1000,
    p_q      text        DEFAULT NULL
)
RETURNS TABLE (
    occurred_day                  date,
    model                         text,
    user_email                    text,
    session_id                    text,
    app_name                      text,
    person                        text,
    repository                    text,
    turns                         bigint,
    input_tokens                  bigint,
    cached_input_tokens           bigint,
    cache_write_tokens            bigint,
    output_tokens                 bigint,
    recorded_cost_usd             numeric,
    unpriced_input_tokens         bigint,
    unpriced_cached_input_tokens  bigint,
    unpriced_cache_write_tokens   bigint,
    unpriced_output_tokens        bigint,
    match_capped                  boolean
)
LANGUAGE plpgsql
STABLE
SET statement_timeout TO '60s'
AS $$
DECLARE
    v_offset integer := greatest(coalesce(p_offset, 0), 0);
    v_limit  integer := least(greatest(coalesce(p_limit, 1000), 1), 1000);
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
    WITH filtered AS (
        SELECT e.*
        FROM public.llm_usage_events AS e
        WHERE (p_from IS NULL OR e.occurred_at >= p_from)
          AND (p_to IS NULL OR e.occurred_at < p_to)
          AND (
              NOT v_apply_filter
              OR e.session_id = ANY (v_session_ids)
          )
    ),
    aggregated AS (
        SELECT
            (f.occurred_at AT TIME ZONE 'UTC')::date AS occurred_day,
            coalesce(nullif(f.model, ''), 'unknown') AS model,
            coalesce(nullif(f.user_email, ''), '') AS user_email,
            ''::text AS session_id,
            coalesce(nullif(f.app_name, ''), '') AS app_name,
            coalesce(
                nullif(f.person, ''),
                nullif(f.user_email, ''),
                'Unattributed'
            ) AS person,
            coalesce(nullif(f.repository, ''), '') AS repository,
            count(*)::bigint AS turns,
            sum(f.input_tokens)::bigint AS input_tokens,
            sum(f.cached_input_tokens)::bigint AS cached_input_tokens,
            sum(f.cache_write_tokens)::bigint AS cache_write_tokens,
            sum(f.output_tokens)::bigint AS output_tokens,
            sum(f.cost_usd) FILTER (WHERE f.cost_usd IS NOT NULL)::numeric
                AS recorded_cost_usd,
            sum(f.input_tokens) FILTER (WHERE f.cost_usd IS NULL)::bigint
                AS unpriced_input_tokens,
            sum(f.cached_input_tokens) FILTER (WHERE f.cost_usd IS NULL)::bigint
                AS unpriced_cached_input_tokens,
            sum(f.cache_write_tokens) FILTER (WHERE f.cost_usd IS NULL)::bigint
                AS unpriced_cache_write_tokens,
            sum(f.output_tokens) FILTER (WHERE f.cost_usd IS NULL)::bigint
                AS unpriced_output_tokens
        FROM filtered AS f
        GROUP BY 1, 2, 3, 5, 6, 7
    )
    SELECT
        a.occurred_day,
        a.model,
        a.user_email,
        a.session_id,
        a.app_name,
        a.person,
        a.repository,
        a.turns,
        a.input_tokens,
        a.cached_input_tokens,
        a.cache_write_tokens,
        a.output_tokens,
        a.recorded_cost_usd,
        coalesce(a.unpriced_input_tokens, 0),
        coalesce(a.unpriced_cached_input_tokens, 0),
        coalesce(a.unpriced_cache_write_tokens, 0),
        coalesce(a.unpriced_output_tokens, 0),
        v_capped AS match_capped
    FROM aggregated AS a
    ORDER BY a.occurred_day, a.user_email, a.app_name, a.model, a.person, a.repository
    OFFSET v_offset
    LIMIT v_limit;
END;
$$;

COMMENT ON FUNCTION public.dashboard_llm_usage_agg(timestamptz, timestamptz, integer, integer, text) IS
    'Cost usage agg from llm_usage_events grouped by repository; optional message-session filter.';

GRANT EXECUTE ON FUNCTION public.dashboard_llm_usage_agg(timestamptz, timestamptz, integer, integer, text)
    TO service_role;

CREATE OR REPLACE FUNCTION public.dashboard_llm_expensive_sessions(
    p_from  timestamptz DEFAULT NULL,
    p_to    timestamptz DEFAULT NULL,
    p_limit integer     DEFAULT 50,
    p_q     text        DEFAULT NULL
)
RETURNS TABLE (
    session_id                    text,
    user_email                    text,
    app_name                      text,
    person                        text,
    repository                    text,
    occurred_at                   timestamptz,
    model                         text,
    turns                         bigint,
    input_tokens                  bigint,
    cached_input_tokens           bigint,
    cache_write_tokens            bigint,
    output_tokens                 bigint,
    total_tokens                  bigint,
    recorded_cost_usd             numeric,
    unpriced_input_tokens         bigint,
    unpriced_cached_input_tokens  bigint,
    unpriced_cache_write_tokens   bigint,
    unpriced_output_tokens        bigint,
    match_capped                  boolean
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
    WITH filtered AS (
        SELECT e.*
        FROM public.llm_usage_events AS e
        WHERE e.session_id IS NOT NULL
          AND e.session_id <> ''
          AND (p_from IS NULL OR e.occurred_at >= p_from)
          AND (p_to IS NULL OR e.occurred_at < p_to)
          AND (
              NOT v_apply_filter
              OR e.session_id = ANY (v_session_ids)
          )
    ),
    per_session_model AS (
        SELECT
            f.session_id,
            (array_agg(f.user_email ORDER BY f.occurred_at DESC))[1] AS user_email,
            (array_agg(f.app_name ORDER BY f.occurred_at DESC))[1] AS app_name,
            (array_agg(
                coalesce(nullif(f.person, ''), nullif(f.user_email, ''), 'Unattributed')
                ORDER BY f.occurred_at DESC
            ))[1] AS person,
            coalesce(nullif(f.repository, ''), '') AS repository,
            max(f.occurred_at) AS occurred_at,
            coalesce(nullif(f.model, ''), 'unknown') AS model,
            count(*)::bigint AS turns,
            sum(f.input_tokens)::bigint AS input_tokens,
            sum(f.cached_input_tokens)::bigint AS cached_input_tokens,
            sum(f.cache_write_tokens)::bigint AS cache_write_tokens,
            sum(f.output_tokens)::bigint AS output_tokens,
            sum(f.cost_usd) FILTER (WHERE f.cost_usd IS NOT NULL)::numeric
                AS recorded_cost_usd,
            coalesce(sum(f.input_tokens) FILTER (WHERE f.cost_usd IS NULL), 0)::bigint
                AS unpriced_input_tokens,
            coalesce(sum(f.cached_input_tokens) FILTER (WHERE f.cost_usd IS NULL), 0)::bigint
                AS unpriced_cached_input_tokens,
            coalesce(sum(f.cache_write_tokens) FILTER (WHERE f.cost_usd IS NULL), 0)::bigint
                AS unpriced_cache_write_tokens,
            coalesce(sum(f.output_tokens) FILTER (WHERE f.cost_usd IS NULL), 0)::bigint
                AS unpriced_output_tokens
        FROM filtered AS f
        GROUP BY f.session_id, coalesce(nullif(f.model, ''), 'unknown'),
            coalesce(nullif(f.repository, ''), '')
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
        p.person,
        p.repository,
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
        p.recorded_cost_usd,
        p.unpriced_input_tokens,
        p.unpriced_cached_input_tokens,
        p.unpriced_cache_write_tokens,
        p.unpriced_output_tokens,
        v_capped AS match_capped
    FROM per_session_model AS p
    INNER JOIN session_totals AS t ON t.session_id = p.session_id
    ORDER BY t.total_tokens DESC, p.session_id, p.model, p.repository;
END;
$$;

COMMENT ON FUNCTION public.dashboard_llm_expensive_sessions(timestamptz, timestamptz, integer, text) IS
    'Top LLM sessions from llm_usage_events grouped by repository; optional p_q via storage_messages.';

GRANT EXECUTE ON FUNCTION public.dashboard_llm_expensive_sessions(timestamptz, timestamptz, integer, text)
    TO service_role;
