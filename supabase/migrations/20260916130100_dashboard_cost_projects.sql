-- Cost by project: resolve llm_usage_events.domain/repository through the
-- self-populated cost_projects registry at query time. Merging a domain into
-- another project rewrites history because the ledger keeps the raw domain.

DROP FUNCTION IF EXISTS public.dashboard_llm_usage_agg(timestamptz, timestamptz, integer, integer, text);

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
    project                       text,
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
    attributed AS (
        SELECT
            f.*,
            coalesce(
                dp.slug,          -- domain mapped to a (possibly merged) project
                rp.slug,          -- repository fallback identity
                nullif(f.domain, ''),  -- unmapped domain is its own project
                ''
            ) AS project_slug
        FROM filtered AS f
        LEFT JOIN public.cost_project_domains AS cd ON cd.domain = f.domain
        LEFT JOIN public.cost_projects AS dp ON dp.id = cd.project_id
        LEFT JOIN public.cost_project_repositories AS cr
            ON cr.repository = f.repository
        LEFT JOIN public.cost_projects AS rp ON rp.id = cr.project_id
    ),
    aggregated AS (
        SELECT
            (a.occurred_at AT TIME ZONE 'UTC')::date AS occurred_day,
            coalesce(nullif(a.model, ''), 'unknown') AS model,
            coalesce(nullif(a.user_email, ''), '') AS user_email,
            ''::text AS session_id,
            coalesce(nullif(a.app_name, ''), '') AS app_name,
            coalesce(
                nullif(a.person, ''),
                nullif(a.user_email, ''),
                'Unattributed'
            ) AS person,
            coalesce(nullif(a.repository, ''), '') AS repository,
            a.project_slug AS project,
            count(*)::bigint AS turns,
            sum(a.input_tokens)::bigint AS input_tokens,
            sum(a.cached_input_tokens)::bigint AS cached_input_tokens,
            sum(a.cache_write_tokens)::bigint AS cache_write_tokens,
            sum(a.output_tokens)::bigint AS output_tokens,
            sum(a.cost_usd) FILTER (WHERE a.cost_usd IS NOT NULL)::numeric
                AS recorded_cost_usd,
            sum(a.input_tokens) FILTER (WHERE a.cost_usd IS NULL)::bigint
                AS unpriced_input_tokens,
            sum(a.cached_input_tokens) FILTER (WHERE a.cost_usd IS NULL)::bigint
                AS unpriced_cached_input_tokens,
            sum(a.cache_write_tokens) FILTER (WHERE a.cost_usd IS NULL)::bigint
                AS unpriced_cache_write_tokens,
            sum(a.output_tokens) FILTER (WHERE a.cost_usd IS NULL)::bigint
                AS unpriced_output_tokens
        FROM attributed AS a
        GROUP BY 1, 2, 3, 5, 6, 7, 8
    )
    SELECT
        g.occurred_day,
        g.model,
        g.user_email,
        g.session_id,
        g.app_name,
        g.person,
        g.repository,
        g.project,
        g.turns,
        g.input_tokens,
        g.cached_input_tokens,
        g.cache_write_tokens,
        g.output_tokens,
        g.recorded_cost_usd,
        coalesce(g.unpriced_input_tokens, 0),
        coalesce(g.unpriced_cached_input_tokens, 0),
        coalesce(g.unpriced_cache_write_tokens, 0),
        coalesce(g.unpriced_output_tokens, 0),
        v_capped AS match_capped
    FROM aggregated AS g
    ORDER BY g.occurred_day, g.user_email, g.app_name, g.model, g.person,
        g.repository, g.project
    OFFSET v_offset
    LIMIT v_limit;
END;
$$;

COMMENT ON FUNCTION public.dashboard_llm_usage_agg(timestamptz, timestamptz, integer, integer, text) IS
    'Cost usage agg from llm_usage_events grouped by repository + project; optional message-session filter.';

GRANT EXECUTE ON FUNCTION public.dashboard_llm_usage_agg(timestamptz, timestamptz, integer, integer, text)
    TO service_role;

-- ---------------------------------------------------------------------------
-- Project → domains/repositories mapping for the Cost projects page.
-- ---------------------------------------------------------------------------

CREATE OR REPLACE FUNCTION public.dashboard_cost_projects()
RETURNS TABLE (
    slug          text,
    name          text,
    source        text,
    domains       text[],
    repositories  text[],
    turns         bigint,
    last_seen_at  timestamptz
)
LANGUAGE plpgsql
STABLE
SET statement_timeout TO '60s'
AS $$
BEGIN
    RETURN QUERY
    WITH proj_events AS (
        -- Mirror dashboard_llm_usage_agg's attribution priority (domain wins)
        -- so each event is counted exactly once, under one project.
        SELECT
            coalesce(dp.id, rp.id) AS project_id,
            e.occurred_at
        FROM public.llm_usage_events AS e
        LEFT JOIN public.cost_project_domains AS cd ON cd.domain = e.domain
        LEFT JOIN public.cost_projects AS dp ON dp.id = cd.project_id
        LEFT JOIN public.cost_project_repositories AS cr
            ON cr.repository = e.repository
        LEFT JOIN public.cost_projects AS rp ON rp.id = cr.project_id
        WHERE coalesce(dp.id, rp.id) IS NOT NULL
    ),
    stats AS (
        SELECT
            pe.project_id,
            count(*)::bigint AS turns,
            max(pe.occurred_at) AS last_seen_at
        FROM proj_events AS pe
        GROUP BY pe.project_id
    )
    SELECT
        p.slug,
        p.name,
        p.source,
        coalesce(dom.arr, ARRAY[]::text[]) AS domains,
        coalesce(rep.arr, ARRAY[]::text[]) AS repositories,
        coalesce(s.turns, 0)::bigint AS turns,
        s.last_seen_at
    FROM public.cost_projects AS p
    LEFT JOIN stats AS s ON s.project_id = p.id
    LEFT JOIN LATERAL (
        SELECT array_agg(cd.domain ORDER BY cd.domain) AS arr
        FROM public.cost_project_domains AS cd
        WHERE cd.project_id = p.id
    ) AS dom ON true
    LEFT JOIN LATERAL (
        SELECT array_agg(cr.repository ORDER BY cr.repository) AS arr
        FROM public.cost_project_repositories AS cr
        WHERE cr.project_id = p.id
    ) AS rep ON true
    ORDER BY p.slug;
END;
$$;

COMMENT ON FUNCTION public.dashboard_cost_projects() IS
    'Project registry with domain/repository mappings and usage stats for the Cost projects page.';

GRANT EXECUTE ON FUNCTION public.dashboard_cost_projects() TO service_role;
