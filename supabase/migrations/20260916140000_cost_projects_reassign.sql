-- Manual mapping correction from the Cost projects page: move a domain or
-- repository mapping to another project (creating the target on first use).
-- History follows automatically because project resolution is a query-time
-- join over these mappings; the ledger is never touched. Emptied source
-- projects are removed so the page stays tidy.

CREATE OR REPLACE FUNCTION public.cost_projects_reassign(
    p_kind        text,   -- 'domain' | 'repository'
    p_key         text,
    p_target_slug text
)
RETURNS json
LANGUAGE plpgsql
AS $$
DECLARE
    v_target uuid;
    v_source uuid;
    v_slug   text;
BEGIN
    IF p_kind NOT IN ('domain', 'repository') THEN
        RAISE EXCEPTION 'p_kind must be ''domain'' or ''repository''';
    END IF;
    v_slug := lower(trim(coalesce(p_target_slug, '')));
    IF v_slug = '' THEN
        RAISE EXCEPTION 'p_target_slug must not be blank';
    END IF;

    -- Create the target project on first use; source mirrors the key kind.
    INSERT INTO public.cost_projects (slug, name, source)
    VALUES (
        v_slug,
        v_slug,
        CASE WHEN p_kind = 'domain' THEN 'domain' ELSE 'repository' END
    )
    ON CONFLICT (slug) DO NOTHING;
    SELECT p.id INTO v_target
    FROM public.cost_projects AS p
    WHERE p.slug = v_slug;

    IF p_kind = 'domain' THEN
        SELECT d.project_id INTO v_source
        FROM public.cost_project_domains AS d
        WHERE d.domain = p_key;
        UPDATE public.cost_project_domains AS d
        SET project_id = v_target
        WHERE d.domain = p_key;
    ELSE
        SELECT r.project_id INTO v_source
        FROM public.cost_project_repositories AS r
        WHERE r.repository = p_key;
        UPDATE public.cost_project_repositories AS r
        SET project_id = v_target
        WHERE r.repository = p_key;
    END IF;

    IF v_source IS NULL THEN
        RAISE EXCEPTION 'mapping key % (%) is not assigned to any project', p_key, p_kind;
    END IF;

    -- Drop the source project when this move left it empty.
    DELETE FROM public.cost_projects AS p
    WHERE p.id = v_source
      AND p.id <> v_target
      AND NOT EXISTS (
          SELECT 1 FROM public.cost_project_domains AS d
          WHERE d.project_id = p.id
      )
      AND NOT EXISTS (
          SELECT 1 FROM public.cost_project_repositories AS r
          WHERE r.project_id = p.id
      );

    RETURN json_build_object('slug', v_slug, 'kind', p_kind, 'key', p_key);
END;
$$;

COMMENT ON FUNCTION public.cost_projects_reassign(text, text, text) IS
    'Move a domain/repository mapping to another project (target created on first use); empties source projects are deleted.';

GRANT EXECUTE ON FUNCTION public.cost_projects_reassign(text, text, text) TO service_role;

-- ---------------------------------------------------------------------------
-- Unknown bucket for the projects page: usage with no URL and no repository
-- at all. Not mappable by definition — shown for visibility only.
-- ---------------------------------------------------------------------------

CREATE OR REPLACE FUNCTION public.dashboard_cost_unattributed()
RETURNS json
LANGUAGE sql
STABLE
SET statement_timeout TO '60s'
AS $$
    SELECT json_build_object(
        'turns', count(*),
        'last_seen_at', max(e.occurred_at)
    )
    FROM public.llm_usage_events AS e
    WHERE (e.domain IS NULL OR e.domain = '')
      AND (e.repository IS NULL OR e.repository = '')
$$;

COMMENT ON FUNCTION public.dashboard_cost_unattributed() IS
    'Turns with neither domain nor repository (unattributable), for the Cost projects page.';

GRANT EXECUTE ON FUNCTION public.dashboard_cost_unattributed() TO service_role;
