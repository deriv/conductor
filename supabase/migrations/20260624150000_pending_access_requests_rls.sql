-- Idempotent RLS for environments that created the table before RLS was in the initial migration.

ALTER TABLE public.pending_access_requests ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS pending_access_requests_service_role ON public.pending_access_requests;
CREATE POLICY pending_access_requests_service_role
    ON public.pending_access_requests
    FOR ALL
    TO service_role
    USING (true)
    WITH CHECK (true);
