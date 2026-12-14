-- Denormalize the owning Slack channel directly onto bughunt_tasks so the
-- bughunt agent can query, create, and update tasks scoped to a channel
-- without joining through bughunt_transcripts. Ad-hoc tasks (created
-- directly by the agent, not extracted from a channel dump) have no
-- transcript, so transcript_id is relaxed to nullable.

ALTER TABLE public.bughunt_tasks
    ALTER COLUMN transcript_id DROP NOT NULL;

ALTER TABLE public.bughunt_tasks
    ADD COLUMN IF NOT EXISTS channel_id TEXT;

UPDATE public.bughunt_tasks t
SET channel_id = tr.slack_channel_id
FROM public.bughunt_transcripts tr
WHERE t.transcript_id = tr.id
  AND t.channel_id IS NULL;

ALTER TABLE public.bughunt_tasks
    ALTER COLUMN channel_id SET NOT NULL;

CREATE INDEX IF NOT EXISTS idx_bughunt_tasks_channel_id
    ON public.bughunt_tasks (channel_id, created_at DESC);

COMMENT ON COLUMN public.bughunt_tasks.channel_id IS
    'Slack channel id this task belongs to; set on every row (from the source transcript, or directly when created ad hoc) so tasks can be queried/created/updated by channel.';
