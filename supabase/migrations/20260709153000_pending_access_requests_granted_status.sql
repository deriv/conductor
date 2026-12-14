-- Allow IAM to mark posted access requests as granted after provisioning.

ALTER TABLE public.pending_access_requests
    DROP CONSTRAINT IF EXISTS pending_access_requests_status_check;

ALTER TABLE public.pending_access_requests
    ADD CONSTRAINT pending_access_requests_status_check
    CHECK (status IN ('pending', 'approved', 'denied', 'posted', 'granted'));
