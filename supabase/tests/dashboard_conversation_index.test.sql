-- Contract tests for dashboard_conversation_index: one row per session with
-- cleaned title + distinct raw senders extracted server-side from the turn
-- read model. Must replicate extractMessageSender + cleanConversationTitle.
BEGIN;
SELECT plan(14);

SELECT has_function('public'::name, 'dashboard_conversation_index'::name, ARRAY['text[]']);

-- Fixture app + sessions (storage_messages FKs into storage_sessions/apps).
INSERT INTO public.storage_apps (app_name) VALUES ('test_app');
INSERT INTO public.storage_sessions (app_name, user_email, id) VALUES
  ('test_app', 'test@example.com', 'sess-one'),
  ('test_app', 'test@example.com', 'sess-two'),
  ('test_app', 'test@example.com', 'sess-three'),
  ('test_app', 'test@example.com', 'sess-four'),
  ('test_app', 'test@example.com', 'sess-five'),
  ('test_app', 'test@example.com', 'sess-six');

-- Fixtures: insert via storage_messages so the sync trigger populates turns.
INSERT INTO public.storage_messages (app_name, user_email, session_id, timestamp, message_data) VALUES
  ('test_app', 'test@example.com', 'sess-one',
   '2026-09-01T10:00:00Z',
   '{"author":"user","content":{"parts":[{"text":"[Slack message from U111] hello there"}]}}'::jsonb),
  ('test_app', 'test@example.com', 'sess-one',
   '2026-09-01T10:00:01Z',
   '{"author":"user","content":{"parts":[{"text":"[Slack message from U222 in #general (channel_id=CABC123, thread_id=1234.5678, message_ts=1234.5678)] hello again"}]}}'::jsonb),
  ('test_app', 'test@example.com', 'sess-one',
   '2026-09-01T10:00:02Z',
   '{"author":"model","content":{"parts":[{"text":"model reply"}]}}'::jsonb),
  ('test_app', 'test@example.com', 'sess-two',
   '2026-09-01T11:00:00Z',
   '{"author":"user","content":{"parts":[{"text":"[slack MESSAGE FROM u9@x.com] hi"}]}}'::jsonb),
  ('test_app', 'test@example.com', 'sess-three',
   '2026-09-01T12:00:00Z',
   '{"author":"user","content":{"parts":[{"text":"junk [Slack message from U333] x"}]}}'::jsonb),
  ('test_app', 'test@example.com', 'sess-four',
   '2026-09-01T13:00:00Z',
   '{"author":"user","content":{"parts":[{"text":"user: typed question"}]}}'::jsonb),
  ('test_app', 'test@example.com', 'sess-five',
   '2026-09-01T14:00:00Z',
   '{"author":"user","content":{"parts":[{"text":"a \n\n  b   c"}]}}'::jsonb),
  ('test_app', 'test@example.com', 'sess-six',
   '2026-09-01T15:00:00Z',
   '{"author":"model","content":{"parts":[{"text":"model only"}]}}'::jsonb);

-- 1 row per session that has at least one user turn (sess-six excluded).
SELECT is(
  (SELECT count(*)::integer FROM public.dashboard_conversation_index(
     ARRAY['sess-one','sess-two','sess-three','sess-four','sess-five','sess-six','sess-seven']::text[])),
  5,
  'one row per session with user turns; model-only and empty sessions absent'
);

-- sess-one: two distinct senders, first user text becomes the title.
SELECT is(
  (SELECT title FROM public.dashboard_conversation_index(ARRAY['sess-one']::text[])),
  'hello there',
  'title is first user turn cleaned'
);
SELECT is(
  (SELECT array_agg(x ORDER BY x)
   FROM public.dashboard_conversation_index(ARRAY['sess-one']::text[]) r,
        LATERAL unnest(r.senders) AS x),
  ARRAY['U111','U222']::text[],
  'distinct senders, suffix (in #chan (channel_id=...)) stripped'
);

-- sess-two: case-insensitive tag.
SELECT is(
  (SELECT senders[1] FROM public.dashboard_conversation_index(ARRAY['sess-two']::text[])),
  'u9@x.com',
  'sender tag matched case-insensitively'
);
SELECT is(
  (SELECT title FROM public.dashboard_conversation_index(ARRAY['sess-two']::text[])),
  'hi',
  'case-insensitive tag stripped from title'
);

-- sess-three: tag not at start still yields a sender; title keeps leading text.
SELECT is(
  (SELECT senders[1] FROM public.dashboard_conversation_index(ARRAY['sess-three']::text[])),
  'U333',
  'tag anywhere still yields the sender'
);
SELECT is(
  (SELECT title FROM public.dashboard_conversation_index(ARRAY['sess-three']::text[])),
  'junk [Slack message from U333] x',
  'title strips only the leading tag'
);

-- sess-four: user: prefix stripped; no senders.
SELECT is(
  (SELECT title FROM public.dashboard_conversation_index(ARRAY['sess-four']::text[])),
  'typed question',
  'user: prefix stripped from title'
);
SELECT is(
  (SELECT senders FROM public.dashboard_conversation_index(ARRAY['sess-four']::text[])),
  '{}'::text[],
  'no tag means empty senders array'
);

-- sess-five: whitespace collapsed in title.
SELECT is(
  (SELECT title FROM public.dashboard_conversation_index(ARRAY['sess-five']::text[])),
  'a b c',
  'whitespace collapsed in title'
);

-- Empty input returns no rows.
SELECT is(
  (SELECT count(*)::integer FROM public.dashboard_conversation_index(ARRAY[]::text[])),
  0,
  'empty session list returns no rows'
);

-- Security: anon/authenticated cannot execute.
SELECT is(
  has_function_privilege('anon', 'public.dashboard_conversation_index(text[])', 'EXECUTE'),
  false,
  'anon cannot execute the rpc'
);
SELECT is(
  has_function_privilege('authenticated', 'public.dashboard_conversation_index(text[])', 'EXECUTE'),
  false,
  'authenticated cannot execute the rpc'
);

SELECT * FROM finish();
ROLLBACK;
