-- Keep session_get for older application revisions during rollout. The new
-- reader uses the chat_events primary key in reverse, then returns each page
-- in append order. Event timestamps can tie or arrive out of order.
ALTER FUNCTION public.runtime_command(uuid,uuid,text,jsonb) RENAME TO runtime_storage_command;
REVOKE ALL ON FUNCTION public.runtime_storage_command(uuid,uuid,text,jsonb)
  FROM PUBLIC, productivity_app;

CREATE FUNCTION public.runtime_command(t uuid,u uuid,op text,p jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
  sid text := p->>'session_id';
  lim integer;
  since double precision;
  cursor_version bigint;
  expected_version bigint;
  cutoff timestamptz;
  s chat_sessions%ROWTYPE;
  shared jsonb;
  history jsonb;
  next_cursor bigint;
BEGIN
  IF op IS DISTINCT FROM 'session_page' THEN
    RETURN public.runtime_storage_command(t,u,op,p);
  END IF;
  IF runtime_role(t,u) IS NULL THEN RETURN '{"error":"forbidden"}'; END IF;
  IF jsonb_typeof(p) IS DISTINCT FROM 'object'
     OR p - ARRAY['session_id','num_recent_events','after_timestamp','before_version','version']
        <> '{}'::jsonb
     OR jsonb_typeof(p->'session_id') IS DISTINCT FROM 'string'
     OR sid !~ '^[a-zA-Z0-9_-]{1,128}$'
     OR jsonb_typeof(p->'num_recent_events') IS DISTINCT FROM 'number'
     OR (p->>'num_recent_events') !~ '^[0-9]{1,2}$'
     OR (p ? 'after_timestamp' AND jsonb_typeof(p->'after_timestamp') <> 'number')
     OR (p ? 'before_version') <> (p ? 'version')
     OR (p ? 'before_version' AND (
       jsonb_typeof(p->'before_version') <> 'number' OR jsonb_typeof(p->'version') <> 'number'
       OR (p->>'before_version') !~ '^[1-9][0-9]{0,18}$'
       OR (p->>'version') !~ '^[1-9][0-9]{0,18}$'
     )) THEN RETURN '{"error":"invalid"}'; END IF;
  lim := (p->>'num_recent_events')::integer;
  IF lim > 16 THEN RETURN '{"error":"invalid"}'; END IF;
  BEGIN
    since := (p->>'after_timestamp')::double precision;
    cursor_version := (p->>'before_version')::bigint;
    expected_version := (p->>'version')::bigint;
  EXCEPTION WHEN numeric_value_out_of_range OR invalid_text_representation THEN
    RETURN '{"error":"invalid"}';
  END;

  -- Reauthorize each independent request. Share the writer's serialization
  -- key and apply expiry on every page even when maintenance is suspended.
  PERFORM pg_advisory_xact_lock(hashtextextended(t::text || u::text, 10));
  cutoff := clock_timestamp() - interval '30 days';
  SELECT * INTO s FROM chat_sessions
    WHERE tenant_id=t AND owner_id=u AND session_id=sid AND updated_at>=cutoff FOR SHARE;
  IF NOT FOUND THEN RETURN '{}'; END IF;
  IF cursor_version IS NOT NULL AND
     (s.version <> expected_version OR cursor_version > s.version) THEN
    RETURN '{"conflict":true}';
  END IF;
  IF cursor_version IS NULL THEN
    SELECT state INTO shared FROM chat_state
      WHERE tenant_id=t AND owner_id=u AND updated_at>=cutoff;
  END IF;
  IF lim > 0 THEN
    WITH candidates AS (
      SELECT version,event FROM chat_events
        WHERE tenant_id=t AND owner_id=u AND session_id=sid
          AND version <= COALESCE(cursor_version - 1,s.version)
          AND (since IS NULL OR (event->>'timestamp')::double precision >= since)
        ORDER BY version DESC LIMIT lim + 1
    ), ranked AS (
      SELECT version,event,row_number() OVER (ORDER BY version DESC) AS pos FROM candidates
    )
    SELECT jsonb_agg(event ORDER BY version) FILTER (WHERE pos <= lim),
           CASE WHEN count(*) > lim THEN min(version) FILTER (WHERE pos <= lim) END
      INTO history,next_cursor FROM ranked;
  END IF;
  RETURN jsonb_build_object('session_id',sid,'version',s.version,
    'events',COALESCE(history,'[]'::jsonb),'before_version',next_cursor)
    || CASE WHEN cursor_version IS NULL THEN
      jsonb_build_object('updated_at',extract(epoch from s.updated_at),
                         'state',s.state || COALESCE(shared,'{}'::jsonb))
    ELSE '{}'::jsonb END;
END
$$;
REVOKE ALL ON FUNCTION public.runtime_command(uuid,uuid,text,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.runtime_command(uuid,uuid,text,jsonb) TO productivity_app;
