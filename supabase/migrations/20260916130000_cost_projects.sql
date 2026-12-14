-- Cost split by project. A project owns zero or more domains (and zero or
-- more repositories as a fallback identity). The registry is self-populating:
-- the first time a domain or repository lands on llm_usage_events, a trigger
-- creates the project and the mapping row — no manual setup. The ledger keeps
-- the RAW domain; project resolution happens at query time, so merging two
-- domains into one project later rewrites history without touching the ledger.

CREATE TABLE IF NOT EXISTS public.cost_projects (
    id          uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
    slug        text        NOT NULL UNIQUE,
    name        text        NOT NULL,
    source      text        NOT NULL DEFAULT 'domain'
        CHECK (source IN ('domain', 'repository')),
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS public.cost_project_domains (
    domain      text        PRIMARY KEY,
    project_id  uuid        NOT NULL REFERENCES public.cost_projects (id)
        ON DELETE CASCADE,
    created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_cost_project_domains_project
    ON public.cost_project_domains (project_id);

CREATE TABLE IF NOT EXISTS public.cost_project_repositories (
    repository  text        PRIMARY KEY,
    project_id  uuid        NOT NULL REFERENCES public.cost_projects (id)
        ON DELETE CASCADE,
    created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_cost_project_repositories_project
    ON public.cost_project_repositories (project_id);

ALTER TABLE public.cost_projects ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.cost_project_domains ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.cost_project_repositories ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS service_role_full_access ON public.cost_projects;
CREATE POLICY service_role_full_access ON public.cost_projects
    FOR ALL TO service_role USING (true) WITH CHECK (true);
DROP POLICY IF EXISTS service_role_full_access ON public.cost_project_domains;
CREATE POLICY service_role_full_access ON public.cost_project_domains
    FOR ALL TO service_role USING (true) WITH CHECK (true);
DROP POLICY IF EXISTS service_role_full_access ON public.cost_project_repositories;
CREATE POLICY service_role_full_access ON public.cost_project_repositories
    FOR ALL TO service_role USING (true) WITH CHECK (true);

GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.cost_projects TO service_role;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.cost_project_domains TO service_role;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.cost_project_repositories TO service_role;

COMMENT ON TABLE public.cost_projects IS
    'Auto-provisioned cost projects; keyed by domain (primary) or repository (fallback).';

-- ---------------------------------------------------------------------------
-- llm_usage_events.domain: raw host the run was working on (never resolved).
-- ---------------------------------------------------------------------------

ALTER TABLE public.llm_usage_events
    ADD COLUMN IF NOT EXISTS domain text;

-- DB boundary for the Python-side 300-char cap (domains.py / attribution.py).
ALTER TABLE public.llm_usage_events
    DROP CONSTRAINT IF EXISTS llm_usage_events_domain_len;
ALTER TABLE public.llm_usage_events
    ADD CONSTRAINT llm_usage_events_domain_len
    CHECK (char_length(domain) <= 300);

CREATE INDEX IF NOT EXISTS idx_llm_usage_events_domain_occurred
    ON public.llm_usage_events (domain, occurred_at DESC)
    WHERE domain IS NOT NULL AND domain <> '';

-- ---------------------------------------------------------------------------
-- URL helpers (IMMUTABLE so backfills and triggers can use them freely).
-- ---------------------------------------------------------------------------

CREATE OR REPLACE FUNCTION public.cost_normalize_host(p_url text)
RETURNS text
LANGUAGE plpgsql
IMMUTABLE
AS $$
DECLARE
    v text;
BEGIN
    v := lower(trim(coalesce(p_url, '')));
    IF v = '' THEN
        RETURN NULL;
    END IF;
    v := regexp_replace(v, '^[a-z][a-z0-9+.-]*://', '');  -- scheme
    v := regexp_replace(v, '^[^@/]*@', '');               -- userinfo
    v := split_part(v, '/', 1);
    v := split_part(v, '?', 1);
    v := split_part(v, '#', 1);
    v := split_part(v, ',', 1);
    v := split_part(v, ':', 1);                           -- port
    v := regexp_replace(v, '^www\.', '');
    v := regexp_replace(v, '\.+$', '');
    IF v = '' OR v !~ '^[a-z0-9]([a-z0-9.-]*[a-z0-9])?$' OR v NOT LIKE '%.%' THEN
        RETURN NULL;
    END IF;
    RETURN v;
END;
$$;

CREATE OR REPLACE FUNCTION public.cost_is_ephemeral_host(p_host text)
RETURNS boolean
LANGUAGE sql
IMMUTABLE
AS $$
    -- Throwaway preview platforms: a new host per deploy is not an identity.
    -- (^|\.) so 'vercel.app' itself matches as well as 'x.vercel.app' — parity
    -- with src/cost/domains.py is_ephemeral_host.
    SELECT lower(coalesce(p_host, '')) ~ '(^|\.)(vercel\.app|netlify\.app|pages\.dev)$'
$$;

CREATE OR REPLACE FUNCTION public.cost_first_url_host(p_text text)
RETURNS text
LANGUAGE plpgsql
IMMUTABLE
AS $$
DECLARE
    m      text[];
    v_host text;
BEGIN
    IF p_text IS NULL THEN
        RETURN NULL;
    END IF;
    FOR m IN SELECT regexp_matches(p_text, 'https?://[^\s<>()"''\]}]+', 'gi')
    LOOP
        v_host := public.cost_normalize_host(m[1]);
        IF v_host IS NULL THEN
            CONTINUE;
        END IF;
        -- GitHub/Slack links are not site identity; previews are throwaway.
        IF v_host IN ('github.com', 'slack.com', 'app.slack.com') THEN
            CONTINUE;
        END IF;
        IF public.cost_is_ephemeral_host(v_host) THEN
            CONTINUE;
        END IF;
        RETURN v_host;
    END LOOP;
    RETURN NULL;
END;
$$;

CREATE OR REPLACE FUNCTION public.cost_github_repo_slug(p_text text)
RETURNS text
LANGUAGE plpgsql
IMMUTABLE
AS $$
DECLARE
    m text[];
BEGIN
    IF p_text IS NULL THEN
        RETURN NULL;
    END IF;
    m := regexp_match(p_text, 'github\.com[:/]+([A-Za-z0-9._-]+)/([A-Za-z0-9._-]+)', 'i');
    IF m IS NULL THEN
        RETURN NULL;
    END IF;
    RETURN lower(m[1] || '/' || regexp_replace(m[2], '\.git$', '', 'i'));
END;
$$;

-- ---------------------------------------------------------------------------
-- Auto-provisioning: first sight of a domain/repo creates project + mapping.
-- ON CONFLICT DO NOTHING keeps manual re-maps (merges) untouched.
-- The two-statement project-then-mapping shape is intentional for readability:
-- ledger inserts are per model turn (low rate) and both statements hit unique
-- indexes, so the per-row overhead is sub-millisecond.
-- ---------------------------------------------------------------------------

CREATE OR REPLACE FUNCTION public.cost_projects_provision(
    p_domain     text,
    p_repository text
)
RETURNS void
LANGUAGE plpgsql
AS $$
BEGIN
    -- Skip when the key is already mapped: a manually merged domain/repo must
    -- not resurrect an empty auto project on the next ledger insert.
    IF p_domain IS NOT NULL AND p_domain <> ''
       AND NOT EXISTS (
           SELECT 1 FROM public.cost_project_domains AS d
           WHERE d.domain = p_domain
       ) THEN
        INSERT INTO public.cost_projects (slug, name, source)
        VALUES (p_domain, p_domain, 'domain')
        ON CONFLICT (slug) DO NOTHING;
        INSERT INTO public.cost_project_domains (domain, project_id)
        SELECT p_domain, p.id
        FROM public.cost_projects AS p
        WHERE p.slug = p_domain
        ON CONFLICT (domain) DO NOTHING;
    END IF;
    IF p_repository IS NOT NULL AND p_repository <> ''
       AND NOT EXISTS (
           SELECT 1 FROM public.cost_project_repositories AS r
           WHERE r.repository = p_repository
       ) THEN
        INSERT INTO public.cost_projects (slug, name, source)
        VALUES (p_repository, p_repository, 'repository')
        ON CONFLICT (slug) DO NOTHING;
        INSERT INTO public.cost_project_repositories (repository, project_id)
        SELECT p_repository, p.id
        FROM public.cost_projects AS p
        WHERE p.slug = p_repository
        ON CONFLICT (repository) DO NOTHING;
    END IF;
END;
$$;

CREATE OR REPLACE FUNCTION public.llm_usage_events_provision_project()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    PERFORM public.cost_projects_provision(NEW.domain, NEW.repository);
    RETURN NEW;
END;
$$;

-- ---------------------------------------------------------------------------
-- Automatic domain ↔ repository pairing.
--
-- Evidence tiers (manual mappings always win — a repo is only re-paired while
-- it sits on a standalone repo-keyed project with no domains):
--   1. declared — ci_browser_jobs dispatches that carry both the target URL
--      and the repository: the caller explicitly stated the site belongs to
--      the repo. QA-platform repos are never dispatch targets, so they can
--      never be mis-paired by this tier.
--   2. co-occurrence — ledger rows carrying both keys; used only when the
--      repo's spread is narrow (≤ 5 distinct domains) and one domain holds
--      ≥ 50% of its co-occurring turns, which filters out platform repos.
-- ---------------------------------------------------------------------------

CREATE OR REPLACE FUNCTION public.cost_projects_pair(
    p_host       text,
    p_repository text
)
RETURNS boolean
LANGUAGE plpgsql
AS $$
DECLARE
    v_domain_project uuid;
    v_repo_project   uuid;
BEGIN
    IF p_host IS NULL OR p_repository IS NULL THEN
        RETURN false;
    END IF;
    IF public.cost_is_ephemeral_host(p_host) THEN
        RETURN false;
    END IF;

    -- Ensure the host has a project (auto-provisions when unmapped).
    PERFORM public.cost_projects_provision(p_host, NULL);
    SELECT d.project_id INTO v_domain_project
    FROM public.cost_project_domains AS d
    WHERE d.domain = p_host;
    IF v_domain_project IS NULL THEN
        RETURN false;
    END IF;

    -- Only re-pair while the repo sits on a standalone repo-keyed project;
    -- once paired (by reconcile or by hand) the mapping is sticky.
    SELECT r.project_id INTO v_repo_project
    FROM public.cost_project_repositories AS r
    JOIN public.cost_projects AS p ON p.id = r.project_id
    WHERE r.repository = p_repository
      AND p.source = 'repository'
      AND NOT EXISTS (
          SELECT 1 FROM public.cost_project_domains AS d
          WHERE d.project_id = p.id
      );
    IF v_repo_project IS NULL OR v_repo_project = v_domain_project THEN
        RETURN false;
    END IF;

    UPDATE public.cost_project_repositories AS r
    SET project_id = v_domain_project
    WHERE r.repository = p_repository;

    DELETE FROM public.cost_projects AS p
    WHERE p.id = v_repo_project
      AND NOT EXISTS (
          SELECT 1 FROM public.cost_project_repositories AS r
          WHERE r.project_id = p.id
      )
      AND NOT EXISTS (
          SELECT 1 FROM public.cost_project_domains AS d
          WHERE d.project_id = p.id
      );
    RETURN true;
END;
$$;

CREATE OR REPLACE FUNCTION public.cost_projects_reconcile()
RETURNS TABLE (
    repository  text,
    paired_with text,
    tier        text
)
LANGUAGE plpgsql
AS $$
BEGIN
    -- Tier 1: declared (url, repository) dispatch pairs.
    RETURN QUERY
    WITH declared AS (
        SELECT
            public.cost_normalize_host(
                j.dashboard->'dispatch_inputs'->>'url'
            ) AS host,
            j.dashboard->>'repository' AS repo,
            count(*) AS jobs
        FROM public.ci_browser_jobs AS j
        WHERE nullif(j.dashboard->>'repository', '') IS NOT NULL
        GROUP BY 1, 2
    ),
    picks AS (
        SELECT d.repo, d.host
        FROM (
            SELECT
                d.*,
                row_number() OVER (PARTITION BY d.repo ORDER BY d.jobs DESC) AS rn,
                sum(d.jobs) OVER (PARTITION BY d.repo) AS repo_total
            FROM declared AS d
            WHERE d.host IS NOT NULL
        ) AS d
        WHERE d.rn = 1
          AND d.jobs >= 2
          AND d.jobs >= 0.5 * d.repo_total
    )
    SELECT p.repo, p.host, 'declared'::text
    FROM picks AS p
    WHERE public.cost_projects_pair(p.host, p.repo);

    -- Tier 2: ledger co-occurrence with a narrow-spread guard.
    RETURN QUERY
    WITH cooc AS (
        SELECT
            e.repository AS repo,
            e.domain AS host,
            count(*) AS turns
        FROM public.llm_usage_events AS e
        JOIN public.cost_project_repositories AS cr
            ON cr.repository = e.repository
        JOIN public.cost_project_domains AS cd ON cd.domain = e.domain
        WHERE e.domain IS NOT NULL AND e.domain <> ''
          AND e.repository IS NOT NULL AND e.repository <> ''
        GROUP BY 1, 2
    ),
    picks AS (
        SELECT c.repo, c.host
        FROM (
            SELECT
                c.*,
                row_number() OVER (PARTITION BY c.repo ORDER BY c.turns DESC) AS rn,
                sum(c.turns) OVER (PARTITION BY c.repo) AS repo_total,
                count(*) OVER (PARTITION BY c.repo) AS n_domains
            FROM cooc AS c
        ) AS c
        WHERE c.rn = 1
          AND c.n_domains <= 5
          AND c.turns >= 10
          AND c.turns >= 0.5 * c.repo_total
    )
    SELECT p.repo, p.host, 'co-occurrence'::text
    FROM picks AS p
    WHERE public.cost_projects_pair(p.host, p.repo);
END;
$$;

GRANT EXECUTE ON FUNCTION public.cost_projects_pair(text, text) TO service_role;
GRANT EXECUTE ON FUNCTION public.cost_projects_reconcile() TO service_role;

-- Daily reconciliation at an off-peak minute; idempotent by design.
-- Hosted Postgres cannot DELETE cron.job; unschedule via pg_cron instead.
DO $$
DECLARE
    existing_job_id bigint;
BEGIN
    SELECT jobid INTO existing_job_id
    FROM cron.job WHERE jobname = 'cost-projects-reconcile' LIMIT 1;
    IF existing_job_id IS NOT NULL THEN
        PERFORM cron.unschedule(existing_job_id);
    END IF;
END;
$$;
SELECT cron.schedule(
    'cost-projects-reconcile',
    '17 3 * * *',
    $$SELECT public.cost_projects_reconcile()$$
);

DROP TRIGGER IF EXISTS llm_usage_events_provision_project ON public.llm_usage_events;
CREATE TRIGGER llm_usage_events_provision_project
    AFTER INSERT OR UPDATE OF domain, repository ON public.llm_usage_events
    FOR EACH ROW
    WHEN (
        (NEW.domain IS NOT NULL AND NEW.domain <> '')
        OR (NEW.repository IS NOT NULL AND NEW.repository <> '')
    )
    EXECUTE FUNCTION public.llm_usage_events_provision_project();

GRANT EXECUTE ON FUNCTION public.cost_normalize_host(text) TO service_role;
GRANT EXECUTE ON FUNCTION public.cost_is_ephemeral_host(text) TO service_role;
GRANT EXECUTE ON FUNCTION public.cost_first_url_host(text) TO service_role;
GRANT EXECUTE ON FUNCTION public.cost_github_repo_slug(text) TO service_role;
GRANT EXECUTE ON FUNCTION public.cost_projects_provision(text, text) TO service_role;

-- ---------------------------------------------------------------------------
-- Backfill. Only fills the new empty domain column (and missing repository
-- from GitHub links); never touches tokens or cost.
-- ---------------------------------------------------------------------------

-- 1) CI browser runs (web quality check / verify): session → job → dispatch URL,
--    falling back to the first usable URL inside the job prompt.
WITH job_hosts AS (
    SELECT DISTINCT ON (j.session_id)
        j.session_id AS session_id,
        coalesce(
            public.cost_normalize_host(
                nullif(j.dashboard->'dispatch_inputs'->>'url', '')
            ),
            public.cost_first_url_host(j.prompt)
        ) AS host
    FROM public.ci_browser_jobs AS j
    WHERE j.session_id IS NOT NULL AND j.session_id <> ''
    ORDER BY j.session_id, j.created_at DESC
)
UPDATE public.llm_usage_events AS e
SET domain = h.host
FROM job_hosts AS h
WHERE e.session_id = h.session_id
  AND e.domain IS NULL
  AND h.host IS NOT NULL
  AND NOT public.cost_is_ephemeral_host(h.host);

-- 2) Cron runs: job_id → cron job definition → first usable URL in the message.
WITH cron_hosts AS (
    SELECT
        j.id::text AS job_id,
        public.cost_first_url_host(j.payload->>'message') AS host
    FROM public.cron_jobs AS j
)
UPDATE public.llm_usage_events AS e
SET domain = h.host
FROM cron_hosts AS h
WHERE e.job_id = h.job_id
  AND e.domain IS NULL
  AND h.host IS NOT NULL;

-- 3) Slack sessions: first user message still in storage_messages → first
--    usable URL; GitHub links fill repository instead. Partial by nature —
--    rows whose messages were deleted stay Unattributed.
WITH first_user_msg AS (
    SELECT DISTINCT ON (m.session_id)
        m.session_id AS session_id,
        coalesce(
            nullif(m.message_data->'content'->'parts'->0->>'text', ''),
            nullif(m.message_data->>'text', ''),
            nullif(m.message_data->'parts'->0->>'text', ''),
            ''
        ) AS body
    FROM public.storage_messages AS m
    WHERE m.message_data->>'author' = 'user'
      AND m.session_id IS NOT NULL AND m.session_id <> ''
      AND EXISTS (
          SELECT 1
          FROM public.llm_usage_events AS e
          WHERE e.session_id = m.session_id
            AND e.domain IS NULL
      )
    ORDER BY m.session_id, m.timestamp ASC
),
targets AS (
    SELECT
        session_id,
        public.cost_first_url_host(body) AS host,
        public.cost_github_repo_slug(body) AS repo
    FROM first_user_msg
)
UPDATE public.llm_usage_events AS e
SET domain = t.host
FROM targets AS t
WHERE e.session_id = t.session_id
  AND e.domain IS NULL
  AND t.host IS NOT NULL
  AND (
      e.user_email LIKE 'thread-%'
      OR e.user_email ~* '^[^@\s]+@[^@\s]+\.[^@\s]+$'
  );

WITH first_user_msg AS (
    SELECT DISTINCT ON (m.session_id)
        m.session_id AS session_id,
        coalesce(
            nullif(m.message_data->'content'->'parts'->0->>'text', ''),
            nullif(m.message_data->>'text', ''),
            nullif(m.message_data->'parts'->0->>'text', ''),
            ''
        ) AS body
    FROM public.storage_messages AS m
    WHERE m.message_data->>'author' = 'user'
      AND m.session_id IS NOT NULL AND m.session_id <> ''
      AND EXISTS (
          SELECT 1
          FROM public.llm_usage_events AS e
          WHERE e.session_id = m.session_id
            AND e.repository IS NULL
      )
    ORDER BY m.session_id, m.timestamp ASC
),
targets AS (
    SELECT
        session_id,
        public.cost_github_repo_slug(body) AS repo
    FROM first_user_msg
)
UPDATE public.llm_usage_events AS e
SET repository = t.repo
FROM targets AS t
WHERE e.session_id = t.session_id
  AND e.repository IS NULL
  AND t.repo IS NOT NULL
  AND (
      e.user_email LIKE 'thread-%'
      OR e.user_email ~* '^[^@\s]+@[^@\s]+\.[^@\s]+$'
  );

-- 4) Provision projects for everything the backfill (and history) produced.
SELECT public.cost_projects_provision(d.domain, NULL)
FROM (
    SELECT DISTINCT domain
    FROM public.llm_usage_events
    WHERE domain IS NOT NULL AND domain <> ''
) AS d;

SELECT public.cost_projects_provision(NULL, r.repository)
FROM (
    SELECT DISTINCT repository
    FROM public.llm_usage_events
    WHERE repository IS NOT NULL AND repository <> ''
) AS r;
