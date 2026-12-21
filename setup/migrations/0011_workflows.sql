-- One versioned, owner-scoped task dependency graph per existing goal.
CREATE TABLE workflow_runs (
  run_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  goal_id uuid NOT NULL UNIQUE, tenant_id uuid NOT NULL, owner_id uuid NOT NULL,
  FOREIGN KEY (tenant_id,owner_id,goal_id)
    REFERENCES task_goals(tenant_id,owner_id,goal_id) ON DELETE CASCADE,
  definition text NOT NULL DEFAULT 'task-dependencies/v1',
  state text NOT NULL DEFAULT 'active' CHECK(state IN ('active','paused','completed','failed','cancelled')),
  version bigint NOT NULL DEFAULT 1,
  max_parallel int NOT NULL CHECK(max_parallel BETWEEN 1 AND 4),
  max_attempts int NOT NULL CHECK(max_attempts BETWEEN 1 AND 5),
  batches_used int NOT NULL DEFAULT 0, retries int NOT NULL DEFAULT 0,
  failure_reason text, updated_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TABLE workflow_steps (
  run_id uuid NOT NULL REFERENCES workflow_runs ON DELETE CASCADE, task_id bigint NOT NULL,
  position int NOT NULL, depends_on bigint[] NOT NULL,
  state text NOT NULL DEFAULT 'pending'
    CHECK(state IN ('pending','running','waiting','completed','failed','cancelled')),
  attempts int NOT NULL DEFAULT 0, lease_id uuid, lease_until timestamptz,
  next_check_at timestamptz DEFAULT clock_timestamp(), output jsonb,
  PRIMARY KEY(run_id,task_id), UNIQUE(run_id,position),
  CHECK ((state='running')=(lease_id IS NOT NULL)),
  CHECK ((lease_id IS NULL)=(lease_until IS NULL))
);
CREATE INDEX workflow_due ON workflow_steps(next_check_at,run_id) WHERE next_check_at IS NOT NULL;
CREATE TABLE workflow_receipts (
  run_id uuid NOT NULL REFERENCES workflow_runs ON DELETE CASCADE,
  request_key uuid NOT NULL, operation text NOT NULL, payload jsonb NOT NULL, response jsonb NOT NULL,
  PRIMARY KEY(run_id,request_key)
);
REVOKE ALL ON workflow_runs, workflow_steps, workflow_receipts FROM PUBLIC, productivity_app;

-- Keep the original command API for flat goals. Once a graph is attached its
-- scheduler owns the work. A manual check must not skip the join or starve
-- unrelated flat goals behind a due workflow.
ALTER FUNCTION task_goal_command(uuid,uuid,text,jsonb) RENAME TO task_goal_base;
REVOKE ALL ON FUNCTION task_goal_base(uuid,uuid,text,jsonb) FROM PUBLIC,productivity_app;
CREATE FUNCTION task_goal_command(p_tenant uuid,p_owner uuid,op text,body jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE g task_goals%ROWTYPE;
BEGIN
  IF op IS DISTINCT FROM 'claim' THEN RETURN task_goal_base(p_tenant,p_owner,op,body); END IF;
  IF COALESCE(runtime_role(p_tenant,p_owner),'') NOT IN ('owner','admin','member')
    THEN RETURN '{"error":"forbidden"}'; END IF;
  IF body IS DISTINCT FROM '{}'::jsonb THEN RETURN '{"error":"invalid"}'; END IF;
  SELECT * INTO g FROM task_goals a WHERE tenant_id=p_tenant AND owner_id=p_owner
    AND state='active' AND next_check_at<=statement_timestamp()
    AND NOT EXISTS(SELECT 1 FROM workflow_runs r WHERE r.goal_id=a.goal_id)
    ORDER BY next_check_at,goal_id LIMIT 1 FOR UPDATE SKIP LOCKED;
  IF NOT FOUND THEN RETURN '{"idle":true}'; END IF;
  IF g.attempts>=3 OR g.checks_used>=g.max_checks THEN
    UPDATE task_goals SET state='failed',version=version+1,updated_at=clock_timestamp(),
      failure_reason=CASE WHEN attempts>=3 THEN 'worker_timeout' ELSE 'budget_exhausted' END,
      lease_id=NULL,lease_until=NULL,approval_id=NULL,approval_task=NULL,
      approval_expires=NULL,approval_task_updated=NULL,next_check_at=NULL
      WHERE goal_id=g.goal_id RETURNING * INTO g;
    INSERT INTO task_goal_notifications(goal_id,version,kind,done_count)
      VALUES(g.goal_id,g.version,'failed',cardinality(g.done_ids));
    RETURN '{"idle":true}';
  END IF;
  UPDATE task_goals SET lease_id=gen_random_uuid(),lease_until=clock_timestamp()+interval '30 seconds',
    next_check_at=clock_timestamp()+interval '30 seconds'+interval '1 second'*(power(2,attempts)+random()),
    checks_used=checks_used+1,attempts=attempts+1
    WHERE goal_id=g.goal_id RETURNING * INTO g;
  RETURN jsonb_build_object('goal_id',g.goal_id,'lease_id',g.lease_id);
END
$$;
REVOKE ALL ON FUNCTION task_goal_command(uuid,uuid,text,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION task_goal_command(uuid,uuid,text,jsonb) TO productivity_app;

CREATE FUNCTION workflow_snapshot(r workflow_runs) RETURNS jsonb LANGUAGE sql STABLE
SET search_path = pg_catalog, public, pg_temp AS $$
  SELECT (to_jsonb(r) - ARRAY['tenant_id','owner_id']) || jsonb_build_object('steps',(
    SELECT jsonb_agg(to_jsonb(s) - ARRAY['lease_id','lease_until','run_id'] ORDER BY position)
    FROM workflow_steps s WHERE run_id = r.run_id))
$$;
REVOKE ALL ON FUNCTION workflow_snapshot(workflow_runs) FROM PUBLIC;

-- Keep the goal as the lifecycle authority, including when membership is revoked.
CREATE FUNCTION cascade_workflow_state() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE rid uuid;
BEGIN
  IF (NEW.state='completed' AND EXISTS(
        SELECT 1 FROM workflow_runs r JOIN workflow_steps s USING(run_id)
        WHERE r.goal_id=NEW.goal_id AND s.state<>'completed'))
     OR (NEW.state='active' AND EXISTS(
        SELECT 1 FROM workflow_runs WHERE goal_id=NEW.goal_id AND state='failed'))
    THEN RAISE check_violation; END IF;
  UPDATE workflow_runs SET state=NEW.state, version=version+1, updated_at=clock_timestamp()
    WHERE goal_id=NEW.goal_id AND (state IN ('active','paused')
     OR (state='failed' AND NEW.state IN ('cancelled','completed')))
    RETURNING run_id INTO rid;
  IF FOUND THEN
    UPDATE workflow_steps SET lease_id=NULL,lease_until=NULL,
      state=CASE WHEN NEW.state='completed' THEN 'completed'
                 WHEN NEW.state IN ('cancelled','failed') THEN NEW.state ELSE 'pending' END,
      next_check_at=CASE WHEN NEW.state='active' THEN clock_timestamp() END
      WHERE run_id=rid AND state<>'completed';
  END IF;
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION cascade_workflow_state() FROM PUBLIC;
CREATE TRIGGER workflow_parent AFTER UPDATE OF state ON task_goals
  FOR EACH ROW WHEN (NEW.state <> OLD.state) EXECUTE FUNCTION cascade_workflow_state();

CREATE FUNCTION workflow_command(t uuid,u uuid,op text,p jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
  g task_goals%ROWTYPE;
  r workflow_runs%ROWTYPE;
  old_receipt workflow_receipts%ROWTYPE;
  gid uuid; rid uuid; k uuid; token uuid;
  ready bigint[]; resolved bigint[] := '{}'; previous_count int;
  result jsonb; capacities int; failed text;
  invalid CONSTANT jsonb := '{"error":"invalid"}';
  conflict CONSTANT jsonb := '{"error":"conflict"}';
  idle CONSTANT jsonb := '{"idle":true}';
BEGIN
  IF COALESCE(runtime_role(t,u),'') NOT IN ('member','owner','admin') THEN
    RETURN '{"error":"forbidden"}';
  END IF;
  IF op IS NULL OR op NOT IN ('workflow_start','workflow_get','workflow_claim',
    'workflow_finish','workflow_retry') OR jsonb_typeof(p) IS DISTINCT FROM 'object'
    OR p ?| ARRAY['tenant_id','owner_id','subject_id'] THEN RETURN invalid; END IF;
  IF op='workflow_start' THEN
    gid := (p->>'goal_id')::uuid;
  ELSE
    rid := (p->>'run_id')::uuid;
    SELECT goal_id INTO gid FROM workflow_runs WHERE run_id=rid AND tenant_id=t AND owner_id=u;
    IF NOT FOUND THEN RETURN '{"error":"not_found"}'; END IF;
  END IF;
  IF op='workflow_claim' THEN
    SELECT * INTO g FROM task_goals WHERE goal_id=gid AND tenant_id=t AND owner_id=u
      FOR UPDATE SKIP LOCKED;
    IF NOT FOUND THEN RETURN idle; END IF;
  ELSE
    SELECT * INTO g FROM task_goals WHERE goal_id=gid AND tenant_id=t AND owner_id=u FOR UPDATE;
    IF NOT FOUND THEN RETURN '{"error":"not_found"}'; END IF;
  END IF;
  SELECT * INTO r FROM workflow_runs WHERE goal_id=gid FOR UPDATE;
  IF op='workflow_get' THEN RETURN workflow_snapshot(r); END IF;
  IF op <> 'workflow_claim' THEN
    k := CASE WHEN op='workflow_finish' THEN (p->>'lease_id')::uuid ELSE (p->>'key')::uuid END;
    IF k IS NULL THEN RETURN invalid; END IF;
    SELECT * INTO old_receipt FROM workflow_receipts WHERE run_id=r.run_id AND request_key=k;
    IF FOUND THEN
      IF old_receipt.payload<>p OR old_receipt.operation<>op THEN RETURN conflict; END IF;
      RETURN old_receipt.response;
    END IF;
  END IF;
  IF g.state<>'active' AND NOT (op='workflow_retry' AND g.state='paused' AND r.state='failed') THEN
    IF op='workflow_claim' THEN RETURN idle; END IF;
    RETURN conflict;
  END IF;
  IF op='workflow_start' THEN
    IF r.run_id IS NOT NULL OR g.lease_until>clock_timestamp() THEN RETURN conflict; END IF;
    IF jsonb_typeof(p->'steps') IS DISTINCT FROM 'array'
       OR jsonb_array_length(p->'steps')<>cardinality(g.task_ids)
       OR EXISTS (SELECT 1 FROM jsonb_array_elements(p->'steps') n
         WHERE jsonb_typeof(n->'depends_on') IS DISTINCT FROM 'array'
           OR jsonb_array_length(n->'depends_on')>31)
      THEN RETURN invalid; END IF;
    IF (SELECT count(*) FROM tasks WHERE tenant_id=t AND created_by_subject_id=u
         AND id=ANY(g.task_ids))<>cardinality(g.task_ids) THEN RETURN conflict; END IF;
    INSERT INTO workflow_runs(goal_id,tenant_id,owner_id,max_parallel,max_attempts)
      VALUES(gid,t,u,(p->>'max_parallel')::int,(p->>'max_attempts')::int)
      RETURNING * INTO r;
    UPDATE task_goals SET next_check_at=clock_timestamp(),lease_id=NULL,lease_until=NULL
      WHERE goal_id=gid;
    rid := r.run_id;
    INSERT INTO workflow_steps(run_id,task_id,position,depends_on)
      SELECT rid,(n->>'task_id')::bigint,pos,
        ARRAY(SELECT jsonb_array_elements_text(n->'depends_on')::bigint)
      FROM jsonb_array_elements(p->'steps') WITH ORDINALITY nodes(n,pos);
    IF EXISTS(SELECT 1 FROM workflow_steps s WHERE run_id=rid AND
        (NOT task_id=ANY(g.task_ids) OR NOT depends_on <@ g.task_ids OR
        cardinality(depends_on)<>(SELECT count(DISTINCT dep) FROM unnest(depends_on) dep))) THEN
      RAISE check_violation;
    END IF;
    -- Bounded topological validation. Raising rolls back the entire graph.
    LOOP
      previous_count := cardinality(resolved);
      SELECT array_agg(task_id) INTO ready FROM workflow_steps
        WHERE run_id=rid AND depends_on <@ resolved AND NOT task_id=ANY(resolved);
      resolved := resolved || COALESCE(ready,'{}');
      EXIT WHEN cardinality(resolved)=cardinality(g.task_ids);
      IF cardinality(resolved)=previous_count THEN RAISE check_violation; END IF;
    END LOOP;
  ELSIF op='workflow_retry' THEN
    IF r.state<>'failed' OR r.version IS DISTINCT FROM (p->>'version')::bigint
      OR r.retries >= 2 OR g.checks_used >= g.max_checks THEN RETURN conflict; END IF;
    UPDATE workflow_steps SET state='pending',attempts=0,next_check_at=clock_timestamp()
      WHERE run_id=rid AND state<>'completed';
    UPDATE workflow_runs SET state='active',failure_reason=NULL,retries=retries+1,
      version=version+1,updated_at=clock_timestamp() WHERE run_id=rid RETURNING * INTO r;
    UPDATE task_goals SET state='active',next_check_at=clock_timestamp(),
      version=version+1,updated_at=clock_timestamp() WHERE goal_id=gid;
    SELECT * INTO r FROM workflow_runs WHERE run_id=rid;
  ELSIF op='workflow_claim' THEN
    IF r.state<>'active' THEN RETURN idle; END IF;
    IF g.checks_used>=g.max_checks AND NOT EXISTS(
      SELECT 1 FROM workflow_steps WHERE run_id=rid AND lease_until>clock_timestamp()
    ) THEN failed := 'budget_exhausted';
    ELSIF EXISTS(SELECT 1 FROM workflow_steps WHERE run_id=rid AND state='running'
      AND lease_until<=clock_timestamp() AND attempts>=r.max_attempts)
      THEN failed := 'worker_timeout';
    END IF;
    IF failed IS NOT NULL THEN
      UPDATE workflow_steps SET state='failed',lease_id=NULL,lease_until=NULL,next_check_at=NULL
        WHERE run_id=rid AND state<>'completed';
      UPDATE workflow_runs SET state='failed',failure_reason=failed,version=version+1,
        updated_at=clock_timestamp() WHERE run_id=rid;
      -- Pause while a deliberate retry is possible. A spent budget is terminal.
      UPDATE task_goals SET state=CASE WHEN r.retries<2 AND g.checks_used<g.max_checks
          THEN 'paused' ELSE 'failed' END,
        failure_reason=CASE WHEN r.retries>=2 OR g.checks_used>=g.max_checks THEN failed END,
        lease_id=NULL,lease_until=NULL,next_check_at=NULL,approval_id=NULL,approval_task=NULL,
        approval_task_updated=NULL,approval_expires=NULL,version=version+1,updated_at=clock_timestamp()
        WHERE goal_id=gid RETURNING * INTO g;
      INSERT INTO task_goal_notifications(goal_id,version,kind,done_count)
        VALUES(gid,g.version,CASE WHEN g.state='paused' THEN 'blocked' ELSE 'failed' END,
          cardinality(g.done_ids));
      RETURN idle;
    END IF;
    IF g.checks_used>=g.max_checks THEN RETURN idle; END IF;
    SELECT r.max_parallel - count(*) INTO capacities FROM workflow_steps
      WHERE run_id=rid AND lease_until>clock_timestamp();
    SELECT array_agg(task_id ORDER BY position) INTO ready FROM (
      SELECT task_id,position FROM workflow_steps s WHERE run_id=rid
        AND next_check_at <= clock_timestamp()
        AND (lease_id IS NULL OR lease_until<=clock_timestamp())
        AND NOT EXISTS(SELECT 1 FROM workflow_steps parent WHERE parent.run_id=rid
          AND parent.task_id=ANY(s.depends_on) AND parent.state<>'completed')
      ORDER BY position LIMIT capacities
    ) eligible;
    IF ready IS NULL THEN RETURN idle; END IF;
    token := gen_random_uuid();
    UPDATE workflow_steps SET lease_id=token, lease_until=clock_timestamp()+interval '30 seconds',
      state='running',attempts=attempts+1,
      next_check_at=clock_timestamp()+interval '30 seconds'
        + interval '1 second' * (power(2,attempts)+random())
      WHERE run_id=rid AND task_id=ANY(ready);
    -- Manual and scheduled claims share the original goal's lifetime budget.
    UPDATE task_goals SET checks_used=checks_used+1 WHERE goal_id=gid;
    UPDATE workflow_runs SET batches_used=batches_used+1,version=version+1,
      updated_at=clock_timestamp() WHERE run_id=rid;
    RETURN jsonb_build_object('run_id',rid,'lease_id',token,'task_ids',ready);
  ELSE
    -- A specialist may request a check, never supply its result. Resolve facts
    -- from current owned tasks and revalidate earlier completions at the join.
    IF r.state<>'active' THEN RETURN conflict; END IF;
    PERFORM id FROM tasks WHERE id=ANY(g.task_ids) AND tenant_id=t AND created_by_subject_id=u
      ORDER BY id FOR SHARE;
    IF NOT EXISTS(SELECT 1 FROM workflow_steps WHERE run_id=rid AND lease_id=k)
      OR EXISTS(SELECT 1 FROM workflow_steps WHERE run_id=rid AND lease_id=k
        AND lease_until<=clock_timestamp()) THEN RETURN conflict; END IF;
    WITH facts AS (
      SELECT s.task_id, COALESCE(a.status,'missing') AS status
      FROM workflow_steps s LEFT JOIN tasks a ON a.id=s.task_id AND a.tenant_id=t
        AND a.created_by_subject_id=u
      WHERE s.run_id=rid AND (s.lease_id=k OR s.state='completed')
    )
    UPDATE workflow_steps s SET lease_id=NULL,lease_until=NULL,
      attempts=CASE WHEN f.status='done' THEN s.attempts ELSE 0 END,
      state=CASE WHEN f.status='done' THEN 'completed' ELSE 'waiting' END,
      next_check_at=CASE WHEN f.status<>'done' THEN
        clock_timestamp()+make_interval(secs=>g.check_interval_seconds) END,
      output=jsonb_build_object('status',f.status,'observed_at',clock_timestamp())
      FROM facts f WHERE s.run_id=rid AND s.task_id=f.task_id;
    UPDATE workflow_runs SET version=version+1,updated_at=clock_timestamp()
      WHERE run_id=rid RETURNING * INTO r;
    IF NOT EXISTS(SELECT 1 FROM workflow_steps WHERE run_id=rid AND state<>'completed') THEN
      result := task_goal_command(t,u,'complete',jsonb_build_object('goal_id',gid,
        'version',g.version,'key',gen_random_uuid()));
      IF result ? 'error' THEN RAISE EXCEPTION 'workflow join failed'; END IF;
      SELECT * INTO r FROM workflow_runs WHERE run_id=rid;
    END IF;
  END IF;
  result := workflow_snapshot(r);
  INSERT INTO workflow_receipts VALUES(rid,k,op,p,result);
  RETURN result;
EXCEPTION WHEN check_violation OR unique_violation OR data_exception OR not_null_violation
  THEN RETURN invalid;
END
$$;
REVOKE ALL ON FUNCTION workflow_command(uuid,uuid,text,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION workflow_command(uuid,uuid,text,jsonb) TO productivity_app;
