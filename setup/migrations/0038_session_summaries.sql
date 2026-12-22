-- The ADK list operation consumes metadata only. Leave the older session_list
-- response available during rollout and keep state out of the new projection.
CREATE INDEX chat_owner_recent ON public.chat_sessions
  (tenant_id, owner_id, updated_at DESC, session_id) INCLUDE (version);

ALTER FUNCTION public.runtime_command(uuid,uuid,text,jsonb) RENAME TO runtime_history_command;
REVOKE ALL ON FUNCTION public.runtime_history_command(uuid,uuid,text,jsonb)
  FROM PUBLIC,productivity_app;

CREATE FUNCTION public.runtime_command(t uuid,u uuid,op text,p jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE
  result jsonb;
  cutoff timestamptz;
BEGIN
  IF op IS DISTINCT FROM 'session_summaries' THEN
    RETURN public.runtime_history_command(t,u,op,p);
  END IF;
  IF runtime_role(t,u) IS NULL THEN RETURN '{"error":"forbidden"}'; END IF;
  IF p IS DISTINCT FROM '{}'::jsonb THEN RETURN '{"error":"invalid"}'; END IF;
  PERFORM pg_advisory_xact_lock(hashtextextended(t::text || u::text,10));
  cutoff := clock_timestamp() - interval '720 hours';
  SELECT jsonb_agg(jsonb_build_object('session_id',session_id,'version',version,
    'updated_at',extract(epoch from updated_at)) ORDER BY updated_at DESC,session_id)
  INTO result FROM (
    SELECT session_id,version,updated_at FROM chat_sessions
      WHERE tenant_id=t AND owner_id=u AND updated_at>=cutoff
      ORDER BY updated_at DESC,session_id LIMIT 100
  ) AS recent;
  RETURN jsonb_build_object('sessions',COALESCE(result,'[]'::jsonb));
END
$$;
REVOKE ALL ON FUNCTION public.runtime_command(uuid,uuid,text,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.runtime_command(uuid,uuid,text,jsonb) TO productivity_app;
