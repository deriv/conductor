-- Service dependency graph edge list.
--
-- Each row represents one directed edge: a Cognito M2M client (the caller)
-- depends on one Cognito resource server (the callee).  The data is parsed
-- from template/modules/user-pool-clients.yml in your M2M auth service
-- repository and populated by the sync-service-dependency-graph Edge Function
-- (scheduled by register_sync_cron_jobs()).
--
-- Agents query this table via service_dependency_tools to answer questions
-- such as "what services does service-a depend on?" and
-- "what services call service-b?".

CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA extensions;

-- ---------------------------------------------------------------------------
-- Table
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS public.service_dependency_edges (
    -- The Cognito UserPoolClient name, e.g. "ServiceAServiceClient"
    client_name         text    NOT NULL,
    -- Calling service name derived from client_name by stripping the
    -- "ServiceClient" or "Client" suffix, e.g. "ServiceA"
    calling_service     text    NOT NULL,
    -- Resource server the client is granted access to, e.g. "ServiceBResourceService"
    depends_on_service  text    NOT NULL,
    -- OAuth scopes granted to this specific dependency, e.g.
    -- ["ServiceBResourceService/read", "ServiceBResourceService/write"]
    allowed_scopes      text[]  NOT NULL DEFAULT '{}',
    -- Owner email addresses listed in the Owners field of the client entry
    owners              text[]  NOT NULL DEFAULT '{}',
    -- true when the client entry carries Environment: staging
    is_test_client      boolean NOT NULL DEFAULT false,
    -- NULL means available in all environments; "staging" means staging only
    environment         text,
    -- GitHub commit SHA of user-pool-clients.yml at time of last sync
    source_sha          text,
    -- Branch synced from (always "master" in production)
    source_branch       text    NOT NULL DEFAULT 'master',
    synced_at           timestamp with time zone NOT NULL DEFAULT now(),

    CONSTRAINT service_dependency_edges_pkey
        PRIMARY KEY (client_name, depends_on_service)
);

-- ---------------------------------------------------------------------------
-- Indexes
-- ---------------------------------------------------------------------------

-- B-tree indexes for exact-match and sort performance
CREATE INDEX IF NOT EXISTS service_dependency_edges_calling_service_idx
    ON public.service_dependency_edges (calling_service);

CREATE INDEX IF NOT EXISTS service_dependency_edges_depends_on_service_idx
    ON public.service_dependency_edges (depends_on_service);

CREATE INDEX IF NOT EXISTS service_dependency_edges_is_test_client_idx
    ON public.service_dependency_edges (is_test_client);

-- Trigram indexes for fast ILIKE partial-name lookups
CREATE INDEX IF NOT EXISTS service_dependency_edges_calling_service_trgm_idx
    ON public.service_dependency_edges
    USING gin (calling_service extensions.gin_trgm_ops);

CREATE INDEX IF NOT EXISTS service_dependency_edges_depends_on_service_trgm_idx
    ON public.service_dependency_edges
    USING gin (depends_on_service extensions.gin_trgm_ops);

CREATE INDEX IF NOT EXISTS service_dependency_edges_client_name_trgm_idx
    ON public.service_dependency_edges
    USING gin (client_name extensions.gin_trgm_ops);

-- ---------------------------------------------------------------------------
-- Trigger: refresh synced_at on update
-- ---------------------------------------------------------------------------

CREATE OR REPLACE FUNCTION public.touch_service_dependency_edges_synced_at()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    NEW.synced_at = now();
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS touch_service_dependency_edges_synced_at
    ON public.service_dependency_edges;

CREATE TRIGGER touch_service_dependency_edges_synced_at
    BEFORE UPDATE ON public.service_dependency_edges
    FOR EACH ROW
    EXECUTE FUNCTION public.touch_service_dependency_edges_synced_at();

-- ---------------------------------------------------------------------------
-- Graph helper RPCs
-- ---------------------------------------------------------------------------

-- Returns every resource server that the given service calls.
-- p_service_name is matched with ILIKE so partial names work,
-- e.g. "ServiceA" matches "ServiceAServiceClient".
CREATE OR REPLACE FUNCTION public.get_service_dependencies(
    p_service_name        text,
    p_include_test_clients boolean DEFAULT false
)
RETURNS TABLE (
    client_name        text,
    calling_service    text,
    depends_on_service text,
    allowed_scopes     text[],
    owners             text[],
    is_test_client     boolean,
    environment        text
)
LANGUAGE sql
STABLE
AS $$
    SELECT
        e.client_name,
        e.calling_service,
        e.depends_on_service,
        e.allowed_scopes,
        e.owners,
        e.is_test_client,
        e.environment
    FROM public.service_dependency_edges e
    WHERE e.calling_service ILIKE '%' || p_service_name || '%'
      AND (p_include_test_clients OR NOT e.is_test_client)
    ORDER BY e.calling_service ASC, e.depends_on_service ASC;
$$;

-- Returns every client (service) that depends on the given resource server.
-- p_service_name is matched with ILIKE, e.g. "ServiceB" matches "ServiceBResourceService".
CREATE OR REPLACE FUNCTION public.get_service_dependents(
    p_service_name        text,
    p_include_test_clients boolean DEFAULT false
)
RETURNS TABLE (
    client_name        text,
    calling_service    text,
    depends_on_service text,
    allowed_scopes     text[],
    owners             text[],
    is_test_client     boolean,
    environment        text
)
LANGUAGE sql
STABLE
AS $$
    SELECT
        e.client_name,
        e.calling_service,
        e.depends_on_service,
        e.allowed_scopes,
        e.owners,
        e.is_test_client,
        e.environment
    FROM public.service_dependency_edges e
    WHERE e.depends_on_service ILIKE '%' || p_service_name || '%'
      AND (p_include_test_clients OR NOT e.is_test_client)
    ORDER BY e.calling_service ASC, e.depends_on_service ASC;
$$;

-- ---------------------------------------------------------------------------
-- Row Level Security
-- ---------------------------------------------------------------------------

ALTER TABLE public.service_dependency_edges ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS service_dependency_edges_select ON public.service_dependency_edges;
CREATE POLICY service_dependency_edges_select
    ON public.service_dependency_edges
    FOR SELECT
    USING (true);

-- The sync job uses a service-role key (bypasses RLS).  Write policies are
-- intentionally omitted for anon/authenticated roles so read-only agents
-- cannot modify the graph.

GRANT SELECT ON public.service_dependency_edges TO anon, authenticated;

GRANT EXECUTE ON FUNCTION public.get_service_dependencies(text, boolean)
    TO anon, authenticated;

GRANT EXECUTE ON FUNCTION public.get_service_dependents(text, boolean)
    TO anon, authenticated;
