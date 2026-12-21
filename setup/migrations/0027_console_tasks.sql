-- Keep the overview contract intact for existing consoles and release probes.
-- A separate read fetches task titles only when someone is building a goal.
CREATE INDEX tasks_console_open ON tasks(tenant_id,created_by_subject_id,id DESC)
  WHERE status <> 'done';

ALTER FUNCTION public.console_command(uuid,uuid,text,jsonb) RENAME TO console_goal_overview;
REVOKE ALL ON FUNCTION public.console_goal_overview(uuid,uuid,text,jsonb)
  FROM PUBLIC,productivity_app;

CREATE FUNCTION public.console_command(t uuid,u uuid,op text,p jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE
  before_id bigint;
  result jsonb;
BEGIN
  IF op IS DISTINCT FROM 'console_tasks' THEN
    RETURN public.console_goal_overview(t,u,op,p);
  END IF;
  IF COALESCE(runtime_role(t,u),'') NOT IN ('member','admin','owner') THEN
    RETURN '{"error":"forbidden"}';
  END IF;
  IF jsonb_typeof(p) IS DISTINCT FROM 'object' OR p-'before_id'<>'{}'::jsonb
     OR (p ? 'before_id' AND (jsonb_typeof(p->'before_id') <> 'number'
         OR p->>'before_id' !~ '^[1-9][0-9]{0,15}$')) THEN
    RETURN '{"error":"invalid"}';
  END IF;
  -- The browser submits JSON numbers. Never round a bigint to a different task.
  before_id := (p->>'before_id')::bigint;
  IF before_id > 9007199254740991 THEN RETURN '{"error":"invalid"}'; END IF;
  WITH candidates AS (
    SELECT id,left(title,180) AS title,status FROM tasks
      WHERE tenant_id=t AND created_by_subject_id=u AND status <> 'done'
        AND id BETWEEN 1 AND COALESCE(before_id-1,9007199254740991)
      ORDER BY id DESC LIMIT 21
  ), ranked AS (
    SELECT *,row_number() OVER (ORDER BY id DESC) AS pos FROM candidates
  )
  SELECT jsonb_build_object(
    'tasks',COALESCE(jsonb_agg(jsonb_build_object(
      'task_id',id,'title',title,'status',status
    ) ORDER BY id DESC) FILTER (WHERE pos<=20),'[]'::jsonb),
    'next_before_id',CASE WHEN count(*)>20 THEN min(id) FILTER (WHERE pos<=20) END
  ) INTO result FROM ranked;
  RETURN result;
END
$$;
REVOKE ALL ON FUNCTION public.console_command(uuid,uuid,text,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.console_command(uuid,uuid,text,jsonb) TO productivity_app;
