BEGIN;
SELECT plan(28);

SELECT has_table('public'::name, 'dashboard_message_turns'::name);
SELECT has_function('public'::name, 'dashboard_message_author'::name, ARRAY['jsonb']);
SELECT has_function('public'::name, 'dashboard_message_user_text'::name, ARRAY['jsonb']);
SELECT has_function('public'::name, 'dashboard_message_has_visible_text'::name, ARRAY['jsonb']);
SELECT has_function('public'::name, 'dashboard_message_is_final_response'::name, ARRAY['jsonb']);

SELECT is(
  public.dashboard_message_author('{"author":{"role":"quality_agent"}}'::jsonb),
  'quality_agent',
  'object author.role matches TypeScript extractAuthor'
);
SELECT is(
  public.dashboard_message_user_text('{"content":{"parts":[{"text":"[Slack message from U123] hello"}]}}'::jsonb),
  '[Slack message from U123] hello',
  'content.parts[0].text is indexed for participant/search text'
);
SELECT ok(
  NOT public.dashboard_message_has_visible_text('{"content":{"parts":[{"function_call":{"name":"search"}}]}}'::jsonb),
  'tool-only turns are not visible'
);
SELECT ok(
  NOT public.dashboard_message_has_visible_text('{"content":{"parts":[{"text":"hidden","thought":true}]}}'::jsonb),
  'thought-only turns are not visible'
);
SELECT ok(
  public.dashboard_message_is_final_response('{"content":{"parts":[{"text":"done"}]}}'::jsonb),
  'text-only model part is final'
);
SELECT ok(
  NOT public.dashboard_message_is_final_response('{"content":{"parts":[{"text":"working"},{"function_call":{"name":"tool"}}]}}'::jsonb),
  'text plus function_call is intermediate'
);

SELECT is(
  public.dashboard_message_user_text('{"text":"plain hello"}'::jsonb),
  'plain hello',
  'top-level text extraction'
);
SELECT is(
  public.dashboard_message_user_text('{"parts":[{"text":"top-level part"}]}'::jsonb),
  'top-level part',
  'top-level parts[0].text extraction'
);
SELECT ok(
  NOT public.dashboard_message_has_visible_text('{"content":{"parts":[{"text":"[Slack message from U123]"}]}}'::jsonb),
  'Slack-tag-only visibility false'
);
SELECT ok(
  public.dashboard_message_has_visible_text('{"text":"hello"}'::jsonb),
  'direct-text visibility true'
);

INSERT INTO public.storage_apps (app_name)
VALUES ('dmt_pgtap_app')
ON CONFLICT (app_name) DO NOTHING;

INSERT INTO public.storage_sessions (app_name, user_email, id)
VALUES ('dmt_pgtap_app', 'dmt-pgtap@example.com', 'dmt-pgtap-session');

INSERT INTO public.storage_messages (
  id, app_name, user_email, session_id, timestamp, message_data
) VALUES (
  '11111111-1111-4111-8111-111111111111'::uuid,
  'dmt_pgtap_app',
  'dmt-pgtap@example.com',
  'dmt-pgtap-session',
  '2026-01-01 00:00:00+00',
  '{"author":"user","content":{"role":"user","parts":[{"text":"hello world"}]}}'::jsonb
);

SELECT is(
  (SELECT count(*)::integer FROM public.dashboard_message_turns
    WHERE message_id = '11111111-1111-4111-8111-111111111111'::uuid),
  1,
  'trigger INSERT creates one row'
);
SELECT is(
  (SELECT (author, content_role, user_text, has_visible_text, is_final_response)
     FROM public.dashboard_message_turns
    WHERE message_id = '11111111-1111-4111-8111-111111111111'::uuid),
  ROW('user'::text, 'user'::text, 'hello world'::text, true, true),
  'inserted derived fields match'
);

UPDATE public.storage_messages
SET message_data = '{"author":"quality_agent","content":{"role":"model","parts":[{"text":"done"}]}}'::jsonb
WHERE id = '11111111-1111-4111-8111-111111111111'::uuid;

SELECT is(
  (SELECT count(*)::integer FROM public.dashboard_message_turns
    WHERE message_id = '11111111-1111-4111-8111-111111111111'::uuid),
  1,
  'trigger UPDATE keeps one row'
);
SELECT is(
  (SELECT (author, content_role, user_text, has_visible_text, is_final_response)
     FROM public.dashboard_message_turns
    WHERE message_id = '11111111-1111-4111-8111-111111111111'::uuid),
  ROW('quality_agent'::text, 'model'::text, NULL::text, true, true),
  'trigger UPDATE refreshes derived fields'
);

DELETE FROM public.storage_messages
WHERE id = '11111111-1111-4111-8111-111111111111'::uuid;

SELECT is(
  (SELECT count(*)::integer FROM public.dashboard_message_turns
    WHERE message_id = '11111111-1111-4111-8111-111111111111'::uuid),
  0,
  'source DELETE cascades'
);

SELECT ok(
  (SELECT relrowsecurity FROM pg_class
    WHERE oid = 'public.dashboard_message_turns'::regclass),
  'table RLS is enabled'
);
SELECT ok(
  EXISTS (
    SELECT 1
    FROM pg_policies
    WHERE schemaname = 'public'
      AND tablename = 'dashboard_message_turns'
      AND policyname = 'service_role_full_access'
  ),
  'service_role_full_access exists'
);
SELECT is(
  has_table_privilege('anon', 'public.dashboard_message_turns', 'SELECT'),
  false,
  'anon lacks SELECT'
);

SELECT ok(
  EXISTS (
    SELECT 1 FROM pg_indexes
    WHERE schemaname = 'public' AND indexname = 'idx_dmt_session_ts'
  ),
  'idx_dmt_session_ts exists'
);
SELECT ok(
  EXISTS (
    SELECT 1 FROM pg_indexes
    WHERE schemaname = 'public' AND indexname = 'idx_dmt_user_ts'
  ),
  'idx_dmt_user_ts exists'
);
SELECT ok(
  EXISTS (
    SELECT 1 FROM pg_indexes
    WHERE schemaname = 'public' AND indexname = 'idx_dmt_model_ts'
  ),
  'idx_dmt_model_ts exists'
);
SELECT ok(
  EXISTS (
    SELECT 1 FROM pg_indexes
    WHERE schemaname = 'public' AND indexname = 'idx_dmt_user_text_trgm'
  ),
  'idx_dmt_user_text_trgm exists'
);

SELECT is(
  has_function_privilege(
    'anon',
    'public.dashboard_backfill_message_turns(integer)',
    'EXECUTE'
  ),
  false,
  'anon lacks EXECUTE on dashboard_backfill_message_turns(integer)'
);

SELECT * FROM finish();
ROLLBACK;
