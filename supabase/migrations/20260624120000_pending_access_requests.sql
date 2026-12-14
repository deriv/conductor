-- Pending Conductor access requests with approver-gated channel posting.

CREATE TABLE IF NOT EXISTS public.pending_access_requests (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'approved', 'denied', 'posted')),
    requester_slack_id TEXT NOT NULL,
    requestee TEXT NOT NULL,
    requestee_slack_id TEXT,
    reason TEXT,
    access_level TEXT NOT NULL DEFAULT 'read'
        CHECK (access_level IN ('read', 'write')),
    requester_channel_id TEXT,
    requester_thread_ts TEXT,
    approval_messages JSONB NOT NULL DEFAULT '[]'::jsonb,
    resolved_by_slack_id TEXT,
    channel_post_channel_id TEXT,
    channel_post_ts TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    resolved_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_pending_access_requests_status
    ON public.pending_access_requests (status)
    WHERE status = 'pending';

COMMENT ON TABLE public.pending_access_requests IS
    'Approval-gated Conductor access requests; channel post happens after approver action.';
COMMENT ON COLUMN public.pending_access_requests.approval_messages IS
    'JSON array of {approver_slack_id, dm_channel_id, message_ts} for button updates.';

-- Stores Slack user IDs and free-text justifications; restrict to service_role.
ALTER TABLE public.pending_access_requests ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS pending_access_requests_service_role ON public.pending_access_requests;
CREATE POLICY pending_access_requests_service_role
    ON public.pending_access_requests
    FOR ALL
    TO service_role
    USING (true)
    WITH CHECK (true);
