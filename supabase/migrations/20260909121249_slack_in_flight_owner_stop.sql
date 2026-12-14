-- Replica-scoped release + durable Stop across the Slack-bot rolling swap.
-- owner_id: only this replica's running rows are marked interrupted on SIGTERM.
-- stop_requested: Stop clicked on a replica that does not yet own the asyncio
-- task is persisted so adopt does not continue the turn.
-- plan_ts: resume updates the existing plan block instead of posting a second one.

ALTER TABLE public.slack_in_flight_turns
    ADD COLUMN IF NOT EXISTS owner_id TEXT NOT NULL DEFAULT '';

ALTER TABLE public.slack_in_flight_turns
    ADD COLUMN IF NOT EXISTS stop_requested BOOLEAN NOT NULL DEFAULT false;

ALTER TABLE public.slack_in_flight_turns
    ADD COLUMN IF NOT EXISTS stop_requested_by TEXT;

ALTER TABLE public.slack_in_flight_turns
    ADD COLUMN IF NOT EXISTS plan_ts TEXT;

CREATE INDEX IF NOT EXISTS slack_in_flight_turns_owner_running_idx
    ON public.slack_in_flight_turns (owner_id)
    WHERE status = 'running';
