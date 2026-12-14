-- Repair dashboard_backfill_message_turns: a data-modifying CTE must be
-- the top-level statement. The expand migration nested INSERT inside
-- FROM (WITH ...), which raises SQLSTATE 0A000.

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
    count(*)::integer,
    (array_agg(u.timestamp ORDER BY u.timestamp DESC, u.message_id DESC))[1],
    (array_agg(u.message_id ORDER BY u.timestamp DESC, u.message_id DESC))[1]
  INTO v_processed, v_batch_last_ts, v_batch_last_id
  FROM upserted AS u;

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

REVOKE ALL ON FUNCTION public.dashboard_backfill_message_turns(integer)
  FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.dashboard_backfill_message_turns(integer)
  TO service_role;
