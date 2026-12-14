-- Dashboard/API on-demand cron trigger. The scheduler claims this JSONB
-- (same overlap pattern as active_run) so Cloudflare Workers can queue a
-- run without calling conductor-server HTTP.
ALTER TABLE public.cron_jobs
    ADD COLUMN IF NOT EXISTS pending_trigger JSONB;
