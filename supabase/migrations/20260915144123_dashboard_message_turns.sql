-- Dashboard LIST/home/Cost search read model over storage_messages.
-- Local/in-repo authoring only; do not apply to QA or production from this change.

CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA extensions;

CREATE OR REPLACE FUNCTION public.dashboard_message_author(p_message_data jsonb)
RETURNS text
LANGUAGE sql
IMMUTABLE
PARALLEL SAFE
SET search_path = ''
AS $$
  SELECT CASE
    WHEN jsonb_typeof(p_message_data -> 'author') = 'string' THEN
      p_message_data ->> 'author'
    WHEN jsonb_typeof(p_message_data -> 'author') = 'object'
         AND jsonb_typeof(p_message_data -> 'author' -> 'role') = 'string' THEN
      p_message_data -> 'author' ->> 'role'
    ELSE
      'unknown'
  END;
$$;

CREATE OR REPLACE FUNCTION public.dashboard_message_content_role(p_message_data jsonb)
RETURNS text
LANGUAGE sql
IMMUTABLE
PARALLEL SAFE
SET search_path = ''
AS $$
  SELECT CASE
    WHEN jsonb_typeof(p_message_data -> 'role') = 'string' THEN
      p_message_data ->> 'role'
    WHEN jsonb_typeof(p_message_data -> 'content') = 'object'
         AND jsonb_typeof(p_message_data -> 'content' -> 'role') = 'string' THEN
      p_message_data -> 'content' ->> 'role'
    ELSE
      'unknown'
  END;
$$;

CREATE OR REPLACE FUNCTION public.dashboard_message_user_text(p_message_data jsonb)
RETURNS text
LANGUAGE sql
IMMUTABLE
PARALLEL SAFE
SET search_path = ''
AS $$
  SELECT coalesce(
    nullif(p_message_data -> 'content' -> 'parts' -> 0 ->> 'text', ''),
    nullif(p_message_data ->> 'text', ''),
    nullif(p_message_data -> 'parts' -> 0 ->> 'text', '')
  );
$$;

CREATE OR REPLACE FUNCTION public.dashboard_message_has_visible_text(p_message_data jsonb)
RETURNS boolean
LANGUAGE plpgsql
IMMUTABLE
PARALLEL SAFE
SET search_path = ''
AS $$
DECLARE
  v_text text := '';
  v_parts jsonb;
  v_part jsonb;
  v_chunk text;
  v_pieces text[] := ARRAY[]::text[];
BEGIN
  IF p_message_data IS NULL THEN
    RETURN false;
  END IF;

  IF jsonb_typeof(p_message_data) = 'string' THEN
    v_text := p_message_data #>> '{}';
  ELSIF jsonb_typeof(p_message_data) = 'object' THEN
    IF jsonb_typeof(p_message_data -> 'text') = 'string' THEN
      v_text := p_message_data ->> 'text';
    ELSIF jsonb_typeof(p_message_data -> 'markdown') = 'string' THEN
      v_text := p_message_data ->> 'markdown';
    ELSIF jsonb_typeof(p_message_data -> 'content') = 'string' THEN
      v_text := p_message_data ->> 'content';
    ELSE
      IF jsonb_typeof(p_message_data -> 'parts') = 'array' THEN
        v_parts := p_message_data -> 'parts';
      ELSIF jsonb_typeof(p_message_data -> 'content') = 'object'
            AND jsonb_typeof(p_message_data -> 'content' -> 'parts') = 'array' THEN
        v_parts := p_message_data -> 'content' -> 'parts';
      END IF;

      IF v_parts IS NOT NULL THEN
        FOR v_part IN SELECT value FROM jsonb_array_elements(v_parts)
        LOOP
          IF jsonb_typeof(v_part) = 'object' THEN
            IF v_part -> 'thought' = 'true'::jsonb THEN
              CONTINUE;
            END IF;
            IF jsonb_typeof(v_part -> 'function_call') = 'object'
               OR jsonb_typeof(v_part -> 'tool_call') = 'object'
               OR jsonb_typeof(v_part -> 'function_response') = 'object'
               OR jsonb_typeof(v_part -> 'tool_response') = 'object'
               OR jsonb_typeof(v_part -> 'executable_code') = 'object'
               OR jsonb_typeof(v_part -> 'code_execution_result') = 'object' THEN
              CONTINUE;
            END IF;
            v_chunk := coalesce(
              CASE WHEN jsonb_typeof(v_part -> 'text') = 'string' THEN v_part ->> 'text' END,
              CASE WHEN jsonb_typeof(v_part -> 'content') = 'string' THEN v_part ->> 'content' END,
              CASE WHEN jsonb_typeof(v_part -> 'markdown') = 'string' THEN v_part ->> 'markdown' END,
              ''
            );
          ELSIF jsonb_typeof(v_part) = 'string' THEN
            v_chunk := v_part #>> '{}';
          ELSE
            v_chunk := '';
          END IF;
          IF v_chunk <> '' THEN
            v_pieces := array_append(v_pieces, v_chunk);
          END IF;
        END LOOP;
        v_text := array_to_string(v_pieces, E'\n\n');
      END IF;
    END IF;
  END IF;

  v_text := btrim(
    regexp_replace(coalesce(v_text, ''), '^\s*\[Slack message from [^\]]+\]\s*', '', 'i')
  );
  RETURN length(v_text) > 0;
END;
$$;

CREATE OR REPLACE FUNCTION public.dashboard_message_is_final_response(p_message_data jsonb)
RETURNS boolean
LANGUAGE sql
IMMUTABLE
PARALLEL SAFE
SET search_path = ''
AS $$
  SELECT
    EXISTS (
      SELECT 1
      FROM jsonb_array_elements(
        CASE
          WHEN jsonb_typeof(p_message_data -> 'content' -> 'parts') = 'array'
            THEN p_message_data -> 'content' -> 'parts'
          ELSE '[]'::jsonb
        END
      ) AS p(part)
      WHERE jsonb_typeof(p.part) = 'object'
        AND jsonb_typeof(p.part -> 'text') = 'string'
        AND length(btrim(p.part ->> 'text')) > 0
    )
    AND NOT EXISTS (
      SELECT 1
      FROM jsonb_array_elements(
        CASE
          WHEN jsonb_typeof(p_message_data -> 'content' -> 'parts') = 'array'
            THEN p_message_data -> 'content' -> 'parts'
          ELSE '[]'::jsonb
        END
      ) AS p(part)
      WHERE jsonb_typeof(p.part) = 'object'
        AND (
          jsonb_typeof(p.part -> 'function_call') = 'object'
          OR jsonb_typeof(p.part -> 'tool_call') = 'object'
        )
    );
$$;

CREATE TABLE public.dashboard_message_turns (
  message_id uuid PRIMARY KEY
    REFERENCES public.storage_messages(id) ON DELETE CASCADE,
  session_id text NOT NULL,
  timestamp timestamptz NOT NULL,
  app_name text NOT NULL,
  user_email text NOT NULL,
  author text NOT NULL,
  content_role text NOT NULL,
  user_text text,
  has_visible_text boolean NOT NULL,
  is_final_response boolean NOT NULL,
  indexed_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX idx_dmt_session_ts
  ON public.dashboard_message_turns (session_id, timestamp, message_id);
CREATE INDEX idx_dmt_user_ts
  ON public.dashboard_message_turns (timestamp, session_id)
  WHERE author = 'user';
CREATE INDEX idx_dmt_model_ts
  ON public.dashboard_message_turns (timestamp, session_id)
  WHERE content_role = 'model';
CREATE INDEX idx_dmt_user_text_trgm
  ON public.dashboard_message_turns
  USING gin (lower(user_text) extensions.gin_trgm_ops)
  WHERE author = 'user' AND user_text IS NOT NULL;

CREATE TABLE public.dashboard_message_turn_sync_state (
  singleton boolean PRIMARY KEY DEFAULT true,
  last_timestamp timestamptz,
  last_message_id uuid,
  updated_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT dashboard_message_turn_sync_state_singleton_true CHECK (singleton = true)
);

INSERT INTO public.dashboard_message_turn_sync_state (
  singleton, last_timestamp, last_message_id
) VALUES (
  true, '-infinity'::timestamptz, '00000000-0000-0000-0000-000000000000'::uuid
);

ALTER TABLE public.dashboard_message_turns ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS service_role_full_access ON public.dashboard_message_turns;
CREATE POLICY service_role_full_access ON public.dashboard_message_turns
    FOR ALL
    TO service_role
    USING (true)
    WITH CHECK (true);

REVOKE ALL ON TABLE public.dashboard_message_turns FROM PUBLIC, anon, authenticated;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.dashboard_message_turns TO service_role;

ALTER TABLE public.dashboard_message_turn_sync_state ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS service_role_full_access ON public.dashboard_message_turn_sync_state;
CREATE POLICY service_role_full_access ON public.dashboard_message_turn_sync_state
    FOR ALL
    TO service_role
    USING (true)
    WITH CHECK (true);

REVOKE ALL ON TABLE public.dashboard_message_turn_sync_state FROM PUBLIC, anon, authenticated;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.dashboard_message_turn_sync_state TO service_role;

CREATE OR REPLACE FUNCTION public.dashboard_sync_message_turn()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
BEGIN
  INSERT INTO public.dashboard_message_turns AS d (
    message_id,
    session_id,
    timestamp,
    app_name,
    user_email,
    author,
    content_role,
    user_text,
    has_visible_text,
    is_final_response
  )
  VALUES (
    NEW.id,
    NEW.session_id,
    NEW.timestamp,
    NEW.app_name,
    NEW.user_email,
    public.dashboard_message_author(NEW.message_data),
    public.dashboard_message_content_role(NEW.message_data),
    CASE
      WHEN public.dashboard_message_author(NEW.message_data) = 'user'
        THEN public.dashboard_message_user_text(NEW.message_data)
      ELSE NULL
    END,
    public.dashboard_message_has_visible_text(NEW.message_data),
    public.dashboard_message_is_final_response(NEW.message_data)
  )
  ON CONFLICT (message_id) DO UPDATE SET
    session_id = EXCLUDED.session_id,
    timestamp = EXCLUDED.timestamp,
    app_name = EXCLUDED.app_name,
    user_email = EXCLUDED.user_email,
    author = EXCLUDED.author,
    content_role = EXCLUDED.content_role,
    user_text = EXCLUDED.user_text,
    has_visible_text = EXCLUDED.has_visible_text,
    is_final_response = EXCLUDED.is_final_response,
    indexed_at = now();
  RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS sync_dashboard_message_turn ON public.storage_messages;
CREATE TRIGGER sync_dashboard_message_turn
AFTER INSERT OR UPDATE OF message_data, session_id, timestamp, app_name, user_email
ON public.storage_messages
FOR EACH ROW
EXECUTE FUNCTION public.dashboard_sync_message_turn();

CREATE OR REPLACE FUNCTION public.dashboard_backfill_message_turns(p_limit integer)
RETURNS TABLE (
  processed integer,
  done boolean,
  cursor_timestamp timestamptz,
  cursor_message_id uuid
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
DECLARE
  v_limit integer;
  v_cursor_ts timestamptz;
  v_cursor_id uuid;
  v_processed integer := 0;
  v_done boolean := false;
  v_batch_last_ts timestamptz;
  v_batch_last_id uuid;
  v_has_later boolean;
  v_missing_ts timestamptz;
  v_missing_id uuid;
  v_pred_ts timestamptz;
  v_pred_id uuid;
BEGIN
  v_limit := greatest(1, least(coalesce(p_limit, 1), 10000));

  SELECT s.last_timestamp, s.last_message_id
  INTO v_cursor_ts, v_cursor_id
  FROM public.dashboard_message_turn_sync_state AS s
  WHERE s.singleton
  FOR UPDATE;

  v_cursor_ts := coalesce(v_cursor_ts, '-infinity'::timestamptz);
  v_cursor_id := coalesce(v_cursor_id, '00000000-0000-0000-0000-000000000000'::uuid);

  SELECT x.cnt, x.timestamp, x.message_id
  INTO v_processed, v_batch_last_ts, v_batch_last_id
  FROM (
    WITH batch AS (
      SELECT
        m.id,
        m.session_id,
        m.timestamp,
        m.app_name,
        m.user_email,
        m.message_data
      FROM public.storage_messages AS m
      WHERE (m.timestamp, m.id) > (v_cursor_ts, v_cursor_id)
      ORDER BY m.timestamp ASC, m.id ASC
      LIMIT v_limit
    ),
    upserted AS (
      INSERT INTO public.dashboard_message_turns AS d (
        message_id,
        session_id,
        timestamp,
        app_name,
        user_email,
        author,
        content_role,
        user_text,
        has_visible_text,
        is_final_response
      )
      SELECT
        b.id,
        b.session_id,
        b.timestamp,
        b.app_name,
        b.user_email,
        public.dashboard_message_author(b.message_data),
        public.dashboard_message_content_role(b.message_data),
        CASE
          WHEN public.dashboard_message_author(b.message_data) = 'user'
            THEN public.dashboard_message_user_text(b.message_data)
          ELSE NULL
        END,
        public.dashboard_message_has_visible_text(b.message_data),
        public.dashboard_message_is_final_response(b.message_data)
      FROM batch AS b
      ON CONFLICT (message_id) DO UPDATE SET
        session_id = EXCLUDED.session_id,
        timestamp = EXCLUDED.timestamp,
        app_name = EXCLUDED.app_name,
        user_email = EXCLUDED.user_email,
        author = EXCLUDED.author,
        content_role = EXCLUDED.content_role,
        user_text = EXCLUDED.user_text,
        has_visible_text = EXCLUDED.has_visible_text,
        is_final_response = EXCLUDED.is_final_response,
        indexed_at = now()
      RETURNING d.timestamp, d.message_id
    )
    SELECT
      count(*)::integer AS cnt,
      (array_agg(u.timestamp ORDER BY u.timestamp DESC, u.message_id DESC))[1] AS timestamp,
      (array_agg(u.message_id ORDER BY u.timestamp DESC, u.message_id DESC))[1] AS message_id
    FROM upserted AS u
  ) AS x;

  v_processed := coalesce(v_processed, 0);

  IF v_processed > 0 THEN
    v_cursor_ts := v_batch_last_ts;
    v_cursor_id := v_batch_last_id;
    UPDATE public.dashboard_message_turn_sync_state
    SET last_timestamp = v_cursor_ts,
        last_message_id = v_cursor_id,
        updated_at = now()
    WHERE singleton;
  END IF;

  SELECT EXISTS (
    SELECT 1
    FROM public.storage_messages AS m
    WHERE (m.timestamp, m.id) > (v_cursor_ts, v_cursor_id)
  ) INTO v_has_later;

  IF v_has_later THEN
    v_done := false;
  ELSE
    SELECT s.timestamp, s.id
    INTO v_missing_ts, v_missing_id
    FROM public.storage_messages AS s
    WHERE NOT EXISTS (
      SELECT 1
      FROM public.dashboard_message_turns AS t
      WHERE t.message_id = s.id
    )
    ORDER BY s.timestamp ASC, s.id ASC
    LIMIT 1;

    IF v_missing_id IS NOT NULL THEN
      SELECT s.timestamp, s.id
      INTO v_pred_ts, v_pred_id
      FROM public.storage_messages AS s
      WHERE (s.timestamp, s.id) < (v_missing_ts, v_missing_id)
      ORDER BY s.timestamp DESC, s.id DESC
      LIMIT 1;

      IF v_pred_id IS NULL THEN
        v_cursor_ts := '-infinity'::timestamptz;
        v_cursor_id := '00000000-0000-0000-0000-000000000000'::uuid;
      ELSE
        v_cursor_ts := v_pred_ts;
        v_cursor_id := v_pred_id;
      END IF;

      UPDATE public.dashboard_message_turn_sync_state
      SET last_timestamp = v_cursor_ts,
          last_message_id = v_cursor_id,
          updated_at = now()
      WHERE singleton;
      v_done := false;
    ELSE
      v_done := true;
    END IF;
  END IF;

  processed := v_processed;
  done := v_done;
  cursor_timestamp := v_cursor_ts;
  cursor_message_id := v_cursor_id;
  RETURN NEXT;
END;
$$;

CREATE OR REPLACE FUNCTION public.dashboard_message_turns_health()
RETURNS TABLE (
  source_count bigint,
  turn_count bigint,
  missing_count bigint,
  latest_source timestamptz,
  latest_turn timestamptz
)
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = ''
AS $$
  SELECT
    (SELECT count(*) FROM public.storage_messages) AS source_count,
    (SELECT count(*) FROM public.dashboard_message_turns) AS turn_count,
    (
      SELECT count(*)
      FROM public.storage_messages AS s
      WHERE NOT EXISTS (
        SELECT 1
        FROM public.dashboard_message_turns AS t
        WHERE t.message_id = s.id
      )
    ) AS missing_count,
    (SELECT max(s.timestamp) FROM public.storage_messages AS s) AS latest_source,
    (SELECT max(t.timestamp) FROM public.dashboard_message_turns AS t) AS latest_turn;
$$;

REVOKE ALL ON FUNCTION public.dashboard_message_author(jsonb) FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.dashboard_message_content_role(jsonb) FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.dashboard_message_user_text(jsonb) FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.dashboard_message_has_visible_text(jsonb) FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.dashboard_message_is_final_response(jsonb) FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.dashboard_sync_message_turn() FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.dashboard_backfill_message_turns(integer) FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.dashboard_message_turns_health() FROM PUBLIC, anon, authenticated;

GRANT EXECUTE ON FUNCTION public.dashboard_message_author(jsonb) TO service_role;
GRANT EXECUTE ON FUNCTION public.dashboard_message_content_role(jsonb) TO service_role;
GRANT EXECUTE ON FUNCTION public.dashboard_message_user_text(jsonb) TO service_role;
GRANT EXECUTE ON FUNCTION public.dashboard_message_has_visible_text(jsonb) TO service_role;
GRANT EXECUTE ON FUNCTION public.dashboard_message_is_final_response(jsonb) TO service_role;
GRANT EXECUTE ON FUNCTION public.dashboard_sync_message_turn() TO service_role;
GRANT EXECUTE ON FUNCTION public.dashboard_backfill_message_turns(integer) TO service_role;
GRANT EXECUTE ON FUNCTION public.dashboard_message_turns_health() TO service_role;
