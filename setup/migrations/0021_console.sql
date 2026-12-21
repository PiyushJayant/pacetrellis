-- Scope the read to this membership, even for tenant administrators. Use the
-- persisted checkpoint counts so the overview and goal detail always agree.
CREATE INDEX task_goals_console ON task_goals(
  tenant_id,owner_id,(state='active') DESC,
  (CASE WHEN state='active' THEN deadline END),updated_at DESC,goal_id
);

CREATE FUNCTION console_command(t uuid,u uuid,op text,p jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp SET timezone='UTC' AS $$
DECLARE result jsonb;
BEGIN
  IF COALESCE(runtime_role(t,u),'') NOT IN ('member','admin','owner') THEN
    RETURN '{"error":"forbidden"}';
  END IF;
  IF op IS DISTINCT FROM 'console_overview' OR p IS DISTINCT FROM '{}'::jsonb THEN
    RETURN '{"error":"invalid"}';
  END IF;
  -- Prioritize the next active deadlines. Fill remaining slots with the most
  -- recently updated paused and terminal goals, breaking ties by UUID.
  WITH selected AS (
    SELECT goal_id,outcome,state,version,deadline,cardinality(done_ids) AS done_count,
      cardinality(task_ids) AS total,blocker,max_checks-checks_used AS checks_left,updated_at
    FROM task_goals WHERE tenant_id=t AND owner_id=u
    ORDER BY (state='active') DESC,CASE WHEN state='active' THEN deadline END,
      updated_at DESC,goal_id LIMIT 100
  )
  SELECT COALESCE(jsonb_agg(jsonb_build_object(
    'goal_id',g.goal_id,'outcome',g.outcome,'state',g.state,'version',g.version,
    'deadline',g.deadline,'done_count',g.done_count,'total',g.total,'blocker',g.blocker,
    'checks_left',g.checks_left,'run_id',r.run_id)
    ORDER BY (g.state='active') DESC,CASE WHEN g.state='active' THEN g.deadline END,
      g.updated_at DESC,g.goal_id),'[]'::jsonb)
    INTO result FROM selected g LEFT JOIN workflow_runs r
      ON r.goal_id=g.goal_id AND r.tenant_id=t AND r.owner_id=u;
  RETURN jsonb_build_object('goals',result,'updated_at',clock_timestamp());
END
$$;
REVOKE ALL ON FUNCTION console_command(uuid,uuid,text,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION console_command(uuid,uuid,text,jsonb) TO productivity_app;
