-- Prevent duplicate pending requests for the same Slack user and access level.

CREATE UNIQUE INDEX IF NOT EXISTS idx_pending_access_requests_unique_pending_slack
    ON public.pending_access_requests (requestee_slack_id, access_level)
    WHERE status = 'pending' AND requestee_slack_id IS NOT NULL;
