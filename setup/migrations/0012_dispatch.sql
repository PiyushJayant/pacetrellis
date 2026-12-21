-- Internal task changes and deferred delivery. Identifiers only, no titles or tokens.
CREATE TABLE task_wakeups (
  tenant_id uuid NOT NULL, owner_id uuid NOT NULL, task_id bigint NOT NULL,
  occurred_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  PRIMARY KEY(tenant_id,owner_id,task_id),
  FOREIGN KEY(tenant_id,owner_id) REFERENCES tenant_memberships ON DELETE CASCADE
);
CREATE INDEX task_wake_order ON task_wakeups(occurred_at);
CREATE INDEX active_goal_tasks ON task_goals USING gin(task_ids) WHERE state='active';

CREATE FUNCTION signal_task_change() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,public,pg_temp AS $$
BEGIN
  IF TG_OP='DELETE' OR OLD.status IS DISTINCT FROM NEW.status THEN
    INSERT INTO task_wakeups(tenant_id,owner_id,task_id)
      VALUES(OLD.tenant_id,OLD.created_by_subject_id,OLD.id)
      ON CONFLICT(tenant_id,owner_id,task_id) DO UPDATE SET occurred_at=clock_timestamp();
  END IF;
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION signal_task_change() FROM PUBLIC;
CREATE TRIGGER wake_on_task_change AFTER UPDATE OF status OR DELETE ON tasks
  FOR EACH ROW EXECUTE FUNCTION signal_task_change();

CREATE TABLE dispatch_jobs (
  job_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  goal_id uuid NOT NULL REFERENCES task_goals ON DELETE CASCADE,
  generation bigint NOT NULL, created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  available_at timestamptz NOT NULL DEFAULT statement_timestamp(),
  attempts int NOT NULL DEFAULT 0 CHECK (attempts BETWEEN 0 AND 5),
  state text NOT NULL DEFAULT 'queued' CHECK(state IN
    ('queued','completed','stale','denied','failed')),
  specialist text NOT NULL DEFAULT 'task_agent' CHECK (specialist='task_agent'),
  capability text NOT NULL DEFAULT 'observe_task_status' CHECK(capability='observe_task_status'),
  workflow_id uuid REFERENCES workflow_runs ON DELETE CASCADE,
  finished_at timestamptz, result jsonb
);
CREATE UNIQUE INDEX dispatch_one_pending ON dispatch_jobs(goal_id) WHERE state='queued';
CREATE INDEX dispatch_due ON dispatch_jobs(available_at) WHERE state='queued';
CREATE INDEX dispatch_history ON dispatch_jobs(goal_id,created_at);
CREATE INDEX goal_scanner ON task_goals(next_check_at) WHERE state='active';
REVOKE ALL ON task_wakeups,dispatch_jobs FROM PUBLIC,productivity_app;

CREATE FUNCTION dispatch_command(op text,p jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE
  lim int; notice task_wakeups%ROWTYPE;
  job dispatch_jobs%ROWTYPE; g task_goals%ROWTYPE;
  t uuid; u uuid; jid uuid; fence uuid; target uuid;
  batch jsonb; outcome jsonb; answer jsonb := '[]'; disposition text;
  invalid CONSTANT jsonb := '{"error":"invalid"}';
BEGIN
  IF jsonb_typeof(p) IS DISTINCT FROM 'object' THEN RETURN invalid; END IF;
  IF op='scan' THEN
    lim := (p->>'limit')::int;
    IF lim IS NULL OR lim NOT BETWEEN 1 AND 20 OR p-'limit'<>'{}'::jsonb THEN RETURN invalid; END IF;
    -- Domain transactions only append a signal. The private scanner consumes
    -- a bounded batch, avoiding task -> goal lock inversion with the worker.
    FOR notice IN SELECT * FROM task_wakeups ORDER BY occurred_at LIMIT lim LOOP
      UPDATE task_goals SET next_check_at=statement_timestamp()
        WHERE tenant_id=notice.tenant_id AND owner_id=notice.owner_id
          AND state='active' AND lease_id IS NULL AND task_ids @> ARRAY[notice.task_id];
      UPDATE workflow_steps s SET next_check_at=statement_timestamp()
        FROM workflow_runs r WHERE r.run_id=s.run_id AND r.tenant_id=notice.tenant_id
          AND r.owner_id=notice.owner_id AND r.state='active' AND s.task_id=notice.task_id
          AND s.state='waiting';
      DELETE FROM task_wakeups WHERE tenant_id=notice.tenant_id AND owner_id=notice.owner_id
        AND task_id=notice.task_id AND occurred_at=notice.occurred_at;
    END LOOP;
    -- A late delivery must not occupy the unique queue slot after an edit,
    -- pause or graph attachment. Already enqueued copies remain harmless.
    UPDATE dispatch_jobs SET state='stale',finished_at=clock_timestamp()
      WHERE job_id IN (
        SELECT d.job_id FROM dispatch_jobs d JOIN task_goals a USING(goal_id)
        LEFT JOIN workflow_runs r ON r.goal_id=a.goal_id AND r.state='active'
        WHERE d.state='queued' AND (a.state<>'active' OR a.version<>d.generation
          OR d.workflow_id IS DISTINCT FROM r.run_id)
        ORDER BY d.created_at LIMIT lim FOR UPDATE OF d SKIP LOCKED
      );
    -- One queued outbox record per goal. Ack loss reuses the same Cloud Tasks name.
    INSERT INTO dispatch_jobs(goal_id,generation,workflow_id)
      SELECT a.goal_id,a.version,r.run_id FROM task_goals a
      LEFT JOIN workflow_runs r ON r.goal_id=a.goal_id AND r.state='active'
      WHERE a.state='active' AND a.next_check_at<=statement_timestamp()
        AND NOT EXISTS(SELECT 1 FROM dispatch_jobs d WHERE d.goal_id=a.goal_id AND d.state='queued')
        AND tenant_actor_role(a.tenant_id,a.owner_id) IN ('member','admin','owner')
      ORDER BY a.next_check_at,a.goal_id LIMIT lim FOR UPDATE OF a SKIP LOCKED
      ON CONFLICT DO NOTHING;
    FOR job IN SELECT * FROM dispatch_jobs WHERE state='queued'
        AND available_at<=statement_timestamp() ORDER BY available_at,job_id
        LIMIT lim FOR UPDATE SKIP LOCKED LOOP
      IF job.attempts>=5 THEN
        UPDATE dispatch_jobs SET state='failed',finished_at=clock_timestamp()
          WHERE job_id=job.job_id;
        UPDATE task_goals SET state='paused',version=version+1,next_check_at=NULL,
          lease_id=NULL,lease_until=NULL,approval_id=NULL,approval_task=NULL,
          approval_task_updated=NULL,approval_expires=NULL,updated_at=clock_timestamp()
          WHERE goal_id=job.goal_id AND state='active' AND version=job.generation;
      ELSE
        UPDATE dispatch_jobs SET attempts=attempts+1,
          available_at=clock_timestamp()+interval '1 second'*(60*power(2,attempts)+random()*10)
          WHERE job_id=job.job_id;
        answer := answer || jsonb_build_array(jsonb_build_object('job_id',job.job_id));
      END IF;
    END LOOP;
    RETURN jsonb_build_object('jobs',answer);
  END IF;
  IF op IS DISTINCT FROM 'work' OR p-'job_id'<>'{}'::jsonb THEN RETURN invalid; END IF;
  jid := (p->>'job_id')::uuid;
  SELECT a.tenant_id,a.owner_id,a.goal_id INTO t,u,target
    FROM dispatch_jobs d JOIN task_goals a USING(goal_id) WHERE d.job_id=jid;
  IF NOT FOUND THEN RETURN '{"status":"stale"}'; END IF;
  -- Lock authorization, parent, delivery, child, then task facts. Never trust
  -- an identity, result or target from the queue.
  IF COALESCE(runtime_role(t,u),'') NOT IN ('owner','admin','member') THEN
    UPDATE dispatch_jobs SET state='denied',finished_at=clock_timestamp()
      WHERE job_id=jid AND state='queued';
    RETURN '{"status":"denied"}';
  END IF;
  SELECT * INTO g FROM task_goals WHERE goal_id=target FOR UPDATE;
  SELECT * INTO job FROM dispatch_jobs WHERE job_id=jid FOR UPDATE;
  IF NOT FOUND OR job.state<>'queued' THEN RETURN '{"status":"duplicate"}'; END IF;
  IF g.state<>'active' OR g.version<>job.generation OR g.next_check_at>clock_timestamp()
     OR job.workflow_id IS DISTINCT FROM (
       SELECT run_id FROM workflow_runs WHERE goal_id=target AND state='active') THEN
    disposition := 'stale';
  ELSIF g.checks_used>=g.max_checks OR g.attempts>=3 THEN
    UPDATE task_goals SET state='failed',failure_reason=CASE WHEN attempts>=3 THEN 'worker_timeout'
       ELSE 'budget_exhausted' END,version=version+1,lease_id=NULL,lease_until=NULL,
       next_check_at=NULL,approval_id=NULL,approval_task=NULL,approval_task_updated=NULL,
       approval_expires=NULL WHERE goal_id=target RETURNING * INTO g;
    INSERT INTO task_goal_notifications(goal_id,version,kind,done_count)
      VALUES(target,g.version,'failed',cardinality(g.done_ids));
    disposition := 'failed';
  ELSE
    IF job.workflow_id IS NOT NULL THEN
      batch := workflow_command(t,u,'workflow_claim',jsonb_build_object('run_id',job.workflow_id));
      IF batch ? 'lease_id' THEN
        outcome := workflow_command(t,u,'workflow_finish',batch-'task_ids');
        IF outcome ? 'error' THEN RAISE EXCEPTION 'workflow checkpoint rejected'; END IF;
      END IF;
    END IF;
    -- A completed workflow already closed the parent. Otherwise reuse its
    -- existing fenced checkpoint operation for the exact dispatched goal.
    IF EXISTS(SELECT 1 FROM workflow_runs WHERE run_id=job.workflow_id AND state='failed') THEN
      outcome := '{"state":"failed"}';
    ELSIF EXISTS(SELECT 1 FROM workflow_runs WHERE run_id=job.workflow_id AND state='active')
       AND NOT EXISTS(SELECT 1 FROM unnest(g.task_ids) id_ WHERE NOT EXISTS(
         SELECT 1 FROM tasks a WHERE a.tenant_id=t AND a.created_by_subject_id=u
           AND a.id=id_ AND a.status='done')) THEN
      -- All facts may already be true. Still execute the remaining dependency
      -- batches and their join instead of bypassing them via the flat checker.
      UPDATE task_goals SET next_check_at=clock_timestamp() WHERE goal_id=target;
    ELSIF EXISTS(SELECT 1 FROM task_goals WHERE goal_id=target AND state='active') THEN
      fence := gen_random_uuid();
      UPDATE task_goals SET lease_id=fence,lease_until=clock_timestamp()+interval '30 seconds',
        checks_used=checks_used+CASE WHEN batch ? 'lease_id' THEN 0 ELSE 1 END,
        attempts=attempts+1 WHERE goal_id=target;
      outcome := task_goal_command(t,u,'checkpoint',
        jsonb_build_object('goal_id',target,'lease_id',fence));
      IF outcome ? 'error' THEN RAISE EXCEPTION 'goal checkpoint rejected'; END IF;
      IF EXISTS(SELECT 1 FROM workflow_steps s WHERE s.run_id=job.workflow_id AND s.state='pending'
          AND NOT EXISTS(SELECT 1 FROM workflow_steps parent WHERE parent.run_id=s.run_id
            AND parent.task_id=ANY(s.depends_on) AND parent.state<>'completed')) THEN
        UPDATE task_goals SET next_check_at=clock_timestamp()
          WHERE goal_id=target AND state='active';
      END IF;
    END IF;
    disposition := CASE WHEN outcome->>'state'='failed' THEN 'failed' ELSE 'completed' END;
  END IF;
  UPDATE dispatch_jobs SET state=disposition,finished_at=clock_timestamp(),
    result=jsonb_build_object('state',outcome->>'state','step_count',
      COALESCE(jsonb_array_length(batch->'task_ids'),0)) WHERE job_id=jid;
  RETURN jsonb_build_object('status',disposition);
EXCEPTION WHEN invalid_text_representation OR numeric_value_out_of_range THEN RETURN invalid;
  WHEN serialization_failure OR deadlock_detected OR lock_not_available THEN RETURN '{"status":"retry"}';
END
$$;
REVOKE ALL ON FUNCTION dispatch_command(text,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION dispatch_command(text,jsonb) TO productivity_app;
