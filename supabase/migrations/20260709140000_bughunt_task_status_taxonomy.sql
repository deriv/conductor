-- Expand bughunt task statuses:
--   to_do | in_progress | released | done | blocked | wont_fix
-- Migrates legacy not_started/unclear → to_do.

ALTER TABLE public.bughunt_tasks
    DROP CONSTRAINT IF EXISTS bughunt_tasks_status_check;

UPDATE public.bughunt_tasks
SET status = 'to_do'
WHERE status IN ('not_started', 'unclear');

ALTER TABLE public.bughunt_tasks
    ADD CONSTRAINT bughunt_tasks_status_check
    CHECK (status IN (
        'to_do',
        'in_progress',
        'released',
        'done',
        'blocked',
        'wont_fix'
    ));
