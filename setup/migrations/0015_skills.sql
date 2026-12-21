-- A trusted user launches a fixed, versioned template over an existing owned plan.
ALTER TABLE workflow_runs ADD COLUMN skill text
  CHECK (skill IN ('learning-sequence/v1','parallel-review/v1'));

CREATE FUNCTION skill_command(t uuid,u uuid,op text,p jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE
  selected text := p->>'skill';
  graph jsonb; began jsonb; ids bigint[];
  gid uuid := (p->>'goal_id')::uuid;
BEGIN
  IF COALESCE(runtime_role(t,u),'') NOT IN ('owner','admin','member') THEN
    RETURN '{"error":"forbidden"}';
  END IF;
  IF op IS DISTINCT FROM 'skill_launch' OR selected IS NULL OR
      selected NOT IN ('learning-sequence/v1','parallel-review/v1') OR
      p - ARRAY['skill','key','goal_id'] <> '{}'::jsonb THEN RETURN '{"error":"invalid"}'; END IF;
  SELECT task_ids INTO ids FROM task_goals WHERE goal_id=gid AND tenant_id=t AND owner_id=u
    FOR UPDATE;
  IF NOT FOUND THEN RETURN '{"error":"not_found"}'; END IF;
  SELECT jsonb_agg(jsonb_build_object('task_id',ids[i],'depends_on',
      CASE WHEN i=1 THEN ARRAY[]::bigint[]
           WHEN selected='learning-sequence/v1' THEN ARRAY[ids[i-1]]
           WHEN i=cardinality(ids) THEN ids[1:i-1] ELSE ARRAY[]::bigint[] END)
      ORDER BY i) INTO graph FROM generate_subscripts(ids,1) i;
  began := workflow_command(t,u,'workflow_start',p || jsonb_build_object(
    'steps',graph,'max_attempts',3,'max_parallel',
    CASE WHEN selected='learning-sequence/v1' THEN 1 ELSE 2 END));
  IF began ? 'error' THEN RETURN began; END IF;
  UPDATE workflow_runs SET skill=selected WHERE goal_id=gid AND skill IS NULL;
  RETURN began || jsonb_build_object('skill',selected);
END
$$;
REVOKE ALL ON FUNCTION skill_command(uuid,uuid,text,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION skill_command(uuid,uuid,text,jsonb) TO productivity_app;

-- Run bounded maintenance only from the private scheduler, including on idle scans.
-- PostgreSQL cascading ownership handles privacy deletion independently of TTL.
CREATE FUNCTION purge_runtime_records(lim integer) RETURNS void
LANGUAGE plpgsql SET search_path=pg_catalog,public,pg_temp AS $$
BEGIN
  DELETE FROM chat_sessions WHERE ctid IN (SELECT ctid FROM chat_sessions
    WHERE updated_at < now()-interval '30 days' ORDER BY updated_at LIMIT lim FOR UPDATE SKIP LOCKED);
  DELETE FROM chat_state WHERE ctid IN (SELECT ctid FROM chat_state
    WHERE updated_at < now()-interval '30 days' ORDER BY updated_at LIMIT lim FOR UPDATE SKIP LOCKED);
  DELETE FROM chat_artifacts WHERE ctid IN (SELECT ctid FROM chat_artifacts
    WHERE created_at < now()-interval '30 days' ORDER BY created_at LIMIT lim FOR UPDATE SKIP LOCKED);
  DELETE FROM dispatch_jobs WHERE job_id IN (SELECT job_id FROM dispatch_jobs
    WHERE finished_at < now()-interval '30 days' ORDER BY finished_at LIMIT lim FOR UPDATE SKIP LOCKED);
  DELETE FROM task_goals WHERE goal_id IN (SELECT goal_id FROM task_goals
    WHERE state IN ('completed','cancelled','failed') AND updated_at < now()-interval '90 days'
    ORDER BY updated_at LIMIT lim FOR UPDATE SKIP LOCKED);
END
$$;
REVOKE ALL ON FUNCTION purge_runtime_records(integer) FROM PUBLIC;
ALTER FUNCTION dispatch_command(text,jsonb) RENAME TO dispatch_task_command;
REVOKE ALL ON FUNCTION dispatch_task_command(text,jsonb) FROM PUBLIC, productivity_app;
CREATE FUNCTION dispatch_command(op text,p jsonb) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE answer jsonb; lim int;
BEGIN
  answer := dispatch_task_command(op,p);
  IF op='scan' AND answer ? 'jobs' THEN
    lim := (p->>'limit')::int;
    PERFORM consolidate_memories(lim);
    PERFORM process_watches(lim);
    PERFORM purge_runtime_records(lim);
  END IF;
  RETURN answer;
END
$$;
REVOKE ALL ON FUNCTION dispatch_command(text,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION dispatch_command(text,jsonb) TO productivity_app;
