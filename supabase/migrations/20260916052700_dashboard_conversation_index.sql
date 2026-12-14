-- Conversations participant index from the turn read model.
-- One row per session: cleaned title + distinct raw senders, extracted
-- server-side so the dashboard stops hauling full user_text payloads
-- (measured 21.7 MB per 15-day index build on prod).
--
-- Semantics replicate conversation-data.ts exactly:
--   sender:  '[Slack message from <speaker>]' at the start (else first tag
--            anywhere), case-insensitive; strip trailing
--            '(...channel_id=...)' then 'in #<channel>' suffixes.
--   title:   first user turn by (timestamp, message_id) whose cleaned text is
--            non-empty; strip leading slack tag, strip 'user:|user-' prefix,
--            collapse whitespace, trim. Capped at 1000 chars for payload.
-- Read-only: SELECT on dashboard_message_turns only. No writer changes.

CREATE OR REPLACE FUNCTION public.dashboard_conversation_index(
    p_session_ids text[]
)
RETURNS TABLE (
    session_id text,
    title      text,
    senders    text[]
)
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = ''
SET statement_timeout TO '60s'
AS $$
BEGIN
    RETURN QUERY
    WITH user_turns AS (
        SELECT
            t.session_id,
            t.timestamp,
            t.message_id,
            -- Sender: prefer the tag at the start, else the first tag anywhere
            -- (case-insensitive, like extractMessageSender). Strip
            -- agent-context suffixes so identity columns only see the speaker.
            btrim(regexp_replace(
                regexp_replace(
                    coalesce(
                        substring(t.user_text from '(?i)^\s*\[slack message from ([^\]]+)\]'),
                        substring(t.user_text from '(?i)\[slack message from ([^\]]+)\]')
                    ),
                    '\s*\([^)]*channel_id\s*=[^)]*\)\s*$', '', 'i'),
                '\s+in\s+#\S+\s*$', '', 'i'))
                AS sender,
            -- Title candidate: cleanConversationTitle on the full text.
            btrim(regexp_replace(
                regexp_replace(
                    regexp_replace(
                        coalesce(t.user_text, ''),
                        '^\s*\[slack message from [^\]]+\]\s*', '', 'i'),
                    '^\s*user\s*[:|-]\s*', '', 'i'),
                '\s+', ' ', 'g'))
                AS clean_text
        FROM public.dashboard_message_turns AS t
        WHERE t.author = 'user'
          AND t.session_id = ANY (p_session_ids)
    )
    SELECT
        u.session_id,
        left((array_agg(u.clean_text ORDER BY u.timestamp, u.message_id)
               FILTER (WHERE u.clean_text <> ''))[1], 1000),
        coalesce(array_agg(DISTINCT u.sender)
                 FILTER (WHERE u.sender IS NOT NULL), '{}'::text[])
    FROM user_turns AS u
    GROUP BY u.session_id
    ORDER BY u.session_id;
END;
$$;

COMMENT ON FUNCTION public.dashboard_conversation_index(text[]) IS
    'Per-session conversation index (title + senders) from dashboard_message_turns; service-role only.';

REVOKE EXECUTE ON FUNCTION public.dashboard_conversation_index(text[])
  FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.dashboard_conversation_index(text[])
  TO service_role;
