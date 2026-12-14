-- Prevent duplicate pending requests for email-only requestees (no Slack ID).

CREATE UNIQUE INDEX IF NOT EXISTS idx_pending_access_requests_unique_pending_email
    ON public.pending_access_requests (requestee, access_level)
    WHERE status = 'pending' AND requestee_slack_id IS NULL;
