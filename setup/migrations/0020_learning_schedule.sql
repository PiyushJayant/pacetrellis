-- A planning read never changes a task, event, goal or budget. Ownership is
-- checked at the current membership, goal and individual source rows.
CREATE INDEX events_learning_owner ON events(tenant_id,created_by_subject_id,date,time);

CREATE FUNCTION learning_command(t uuid,u uuid,op text,p jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp SET timezone='UTC' AS $$
DECLARE
  g task_goals%ROWTYPE;
  gid uuid;
  anchor timestamptz;
  result jsonb;
  invalid CONSTANT jsonb := '{"error":"invalid"}';
BEGIN
  IF COALESCE(runtime_role(t,u),'') NOT IN ('member','admin','owner') THEN
    RETURN '{"error":"forbidden"}';
  END IF;
  IF op IS DISTINCT FROM 'learning_inputs' OR jsonb_typeof(p) IS DISTINCT FROM 'object'
    OR p-'goal_id'<>'{}'::jsonb OR jsonb_typeof(p->'goal_id') IS DISTINCT FROM 'string'
    THEN RETURN invalid;
  END IF;
  gid:=(p->>'goal_id')::uuid;
  SELECT * INTO g FROM task_goals WHERE goal_id=gid AND tenant_id=t AND owner_id=u FOR SHARE;
  IF NOT FOUND THEN RETURN '{"error":"not_found"}'; END IF;
  IF g.state<>'active' THEN RETURN '{"error":"conflict"}'; END IF;
  anchor:=clock_timestamp();

  -- All inputs come from one snapshot. Only confirmed, unexpired preferences
  -- can define local wall time. Include ongoing and cross-midnight events.
  WITH prefs AS MATERIALIZED (
    SELECT COALESCE(max(value) FILTER(WHERE topic='timezone'),'UTC') AS zone_name,
           COALESCE(max(value) FILTER(WHERE topic='work_hours'),'09:00-18:00') AS hours
    FROM scoped_memories WHERE tenant_id=t AND owner_id=u AND source='user_confirmed'
      AND kind IN ('fact','preference') AND expires_at>anchor
  ), plan AS (
    SELECT COALESCE(jsonb_agg(jsonb_build_object(
        'task_id',i.id,'title',COALESCE(NULLIF(left(btrim(a.title),180),''),'Untitled task'))
        ORDER BY i.pos) FILTER(WHERE a.status<>'done'),'[]'::jsonb) AS unfinished,
      COALESCE(jsonb_agg(i.id ORDER BY i.pos) FILTER(WHERE a.id IS NULL),'[]'::jsonb) AS missing
    FROM unnest(g.task_ids) WITH ORDINALITY i(id,pos)
    LEFT JOIN tasks a ON a.id=i.id AND a.tenant_id=t AND a.created_by_subject_id=u
  ), calendar AS (
    SELECT (e.date+e.time) AT TIME ZONE prefs.zone_name AS starts,
      make_interval(mins=>e.duration_minutes) AS duration
    FROM events e CROSS JOIN prefs WHERE e.tenant_id=t AND e.created_by_subject_id=u
      AND e.date<=(anchor AT TIME ZONE 'UTC')::date+32
  ), overlaps_window AS (
    SELECT starts,starts+duration AS ends FROM calendar
    WHERE starts<anchor+interval '744 hours' AND starts+duration>anchor LIMIT 501
  ), schedule AS (
    SELECT count(*) AS total,COALESCE(jsonb_agg(
      jsonb_build_object('start',starts,'end',ends) ORDER BY starts,ends),'[]'::jsonb) AS busy
    FROM overlaps_window
  )
  SELECT CASE WHEN schedule.total>500 THEN '{"error":"conflict"}'::jsonb
    ELSE jsonb_build_object(
      'goal_id',gid,'version',g.version,'outcome',g.outcome,'deadline',g.deadline,'now',anchor,
      'checks_left',g.max_checks-g.checks_used,'timezone',prefs.zone_name,'work_hours',prefs.hours,
      'tasks',plan.unfinished,'missing_ids',plan.missing,'busy',schedule.busy) END
    INTO result FROM prefs CROSS JOIN plan CROSS JOIN schedule;
  RETURN result;
EXCEPTION WHEN invalid_text_representation OR datetime_field_overflow THEN RETURN invalid;
END
$$;
REVOKE ALL ON FUNCTION learning_command(uuid,uuid,text,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION learning_command(uuid,uuid,text,jsonb) TO productivity_app;
