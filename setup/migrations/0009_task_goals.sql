-- A task-progress/v1 run owns one ordered plan, one recoverable job and at most
-- one pending MARK_TASK_DONE decision. Never load this API as a model tool.
CREATE TABLE task_goals (
  goal_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id UUID NOT NULL,
  owner_id UUID NOT NULL,
  FOREIGN KEY (tenant_id, owner_id)
    REFERENCES tenant_memberships(tenant_id, subject_id) ON DELETE CASCADE,
  UNIQUE (tenant_id, owner_id, goal_id),
  workflow TEXT NOT NULL DEFAULT 'task-progress/v1' CHECK (workflow = 'task-progress/v1'),
  source_request TEXT NOT NULL CHECK (length(btrim(source_request)) BETWEEN 1 AND 1000),
  outcome TEXT NOT NULL CHECK (length(btrim(outcome)) BETWEEN 1 AND 500),
  task_ids BIGINT[] NOT NULL CHECK (cardinality(task_ids) BETWEEN 1 AND 32),
  deadline TIMESTAMPTZ NOT NULL CHECK (isfinite(deadline)),
  state TEXT NOT NULL DEFAULT 'active'
    CHECK (state IN ('active','paused','completed','cancelled','failed')),
  version BIGINT NOT NULL DEFAULT 1,
  done_ids BIGINT[] NOT NULL DEFAULT '{}',
  blocker TEXT CHECK (blocker IN ('overdue','missing_task')),
  failure_reason TEXT CHECK (failure_reason IN ('budget_exhausted','worker_timeout')),
  next_check_at TIMESTAMPTZ DEFAULT clock_timestamp(),
  check_interval_seconds INTEGER NOT NULL CHECK (check_interval_seconds BETWEEN 60 AND 86400),
  max_checks INTEGER NOT NULL CHECK (max_checks BETWEEN 1 AND 1000),
  checks_used INTEGER NOT NULL DEFAULT 0 CHECK (checks_used BETWEEN 0 AND max_checks),
  attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts BETWEEN 0 AND 3),
  lease_id UUID,
  lease_until TIMESTAMPTZ,
  last_checkpoint UUID,
  approval_id UUID,
  approval_task BIGINT,
  approval_expires TIMESTAMPTZ,
  approval_task_updated TIMESTAMPTZ,
  created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
  CHECK ((state = 'active') = (next_check_at IS NOT NULL)),
  CHECK ((lease_id IS NULL) = (lease_until IS NULL)),
  CHECK (state = 'active' OR (lease_id IS NULL AND approval_id IS NULL))
);
CREATE INDEX task_goals_due_idx ON task_goals(tenant_id, owner_id, next_check_at, goal_id)
  WHERE state = 'active';

CREATE TABLE task_goal_receipts (
  tenant_id UUID NOT NULL,
  owner_id UUID NOT NULL,
  request_key UUID NOT NULL,
  goal_id UUID NOT NULL,
  operation TEXT NOT NULL,
  payload JSONB NOT NULL,
  result JSONB NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
  PRIMARY KEY (tenant_id, owner_id, request_key),
  FOREIGN KEY (tenant_id, owner_id, goal_id)
    REFERENCES task_goals(tenant_id, owner_id, goal_id) ON DELETE CASCADE
);
CREATE INDEX task_goal_receipts_goal_idx ON task_goal_receipts(goal_id);

-- Durable in-app inbox. The user polls by goal. External delivery is disabled.
CREATE TABLE task_goal_notifications (
  goal_id UUID NOT NULL REFERENCES task_goals ON DELETE CASCADE,
  version BIGINT NOT NULL,
  kind TEXT NOT NULL CHECK (kind IN ('progress','blocked','completed','failed')),
  done_count INTEGER NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
  PRIMARY KEY (goal_id, version)
);
REVOKE ALL ON task_goals, task_goal_receipts, task_goal_notifications
  FROM PUBLIC, productivity_app;

-- Re-enrolling a user must never restore an outstanding lease or approval.
CREATE FUNCTION pause_task_goals_on_revocation()
RETURNS TRIGGER LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
  UPDATE task_goals SET state = 'paused', version = version + 1, next_check_at = NULL,
    lease_id = NULL, lease_until = NULL, attempts = 0, approval_id = NULL,
    approval_task = NULL, approval_task_updated = NULL, approval_expires = NULL,
    updated_at = clock_timestamp()
  WHERE tenant_id = NEW.tenant_id AND owner_id = NEW.subject_id AND state = 'active';
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION pause_task_goals_on_revocation() FROM PUBLIC;
CREATE TRIGGER task_goals_revoke AFTER UPDATE OF status, role ON tenant_memberships
FOR EACH ROW WHEN (NEW.status <> 'active' OR NEW.role = 'viewer')
EXECUTE FUNCTION pause_task_goals_on_revocation();

CREATE FUNCTION task_goal_snapshot(g task_goals)
RETURNS JSONB LANGUAGE sql STABLE SET search_path = pg_catalog, public, pg_temp AS $$
  SELECT (to_jsonb(g) - ARRAY['tenant_id','owner_id','lease_id','lease_until',
            'last_checkpoint','approval_task_updated']) ||
    jsonb_build_object(
      'criteria', 'all_tasks_done',
      'done_count', cardinality(g.done_ids),
      'next_action', CASE
        WHEN g.state <> 'active' THEN NULL
        WHEN g.approval_id IS NOT NULL AND g.approval_expires > statement_timestamp()
          THEN 'review_mark_done'
        WHEN g.blocker = 'missing_task' THEN 'review_missing_task'
        ELSE 'check_tasks' END
    )
$$;
REVOKE ALL ON FUNCTION task_goal_snapshot(task_goals) FROM PUBLIC;

CREATE FUNCTION task_goal_command(p_tenant UUID, p_owner UUID, op TEXT, body JSONB)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
  g task_goals%ROWTYPE;
  receipt task_goal_receipts%ROWTYPE;
  k UUID;
  plan BIGINT[];
  done BIGINT[];
  task BIGINT;
  task_stamp TIMESTAMPTZ;
  missing BOOLEAN;
  issue TEXT;
  notice TEXT;
  response JSONB;
  changed BOOLEAN := false;
  invalid CONSTANT JSONB := '{"error":"invalid"}';
  conflict CONSTANT JSONB := '{"error":"conflict"}';
BEGIN
  -- Hold authorization through commit. A pending revocation that wins the
  -- row lock is observed before a claim, effect, replay or read is allowed.
  -- Match the tenant -> subject -> membership lock order in migration 0008.
  PERFORM 1 FROM tenants WHERE id = p_tenant AND status = 'active' FOR SHARE;
  IF NOT FOUND THEN RETURN '{"error":"forbidden"}'; END IF;
  PERFORM 1 FROM subjects WHERE id = p_owner AND disabled_at IS NULL FOR SHARE;
  IF NOT FOUND THEN RETURN '{"error":"forbidden"}'; END IF;
  PERFORM 1 FROM tenant_memberships
    WHERE tenant_id = p_tenant AND subject_id = p_owner
      AND status = 'active' AND role IN ('member','owner','admin') FOR SHARE;
  IF NOT FOUND THEN RETURN '{"error":"forbidden"}'; END IF;
  IF op IS NULL OR op NOT IN ('create','get','update','pause','resume','cancel',
      'complete','propose','approve','claim','checkpoint')
      OR jsonb_typeof(body) IS DISTINCT FROM 'object'
      OR body ?| ARRAY['tenant_id','subject_id','owner_id'] THEN RETURN invalid; END IF;

  IF op NOT IN ('get','claim','checkpoint') THEN
    k := (body->>'key')::uuid;
    IF k IS NULL THEN RETURN invalid; END IF;
    PERFORM pg_advisory_xact_lock(hashtextextended(p_tenant::text || p_owner::text || k::text, 0));
    SELECT * INTO receipt FROM task_goal_receipts
      WHERE tenant_id = p_tenant AND owner_id = p_owner AND request_key = k;
    IF FOUND THEN
      IF receipt.operation <> op OR receipt.payload <> body THEN RETURN conflict; END IF;
      RETURN receipt.result;
    END IF;
  END IF;

  IF op = 'create' THEN
    IF jsonb_typeof(body->'task_ids') IS DISTINCT FROM 'array'
        OR jsonb_array_length(body->'task_ids') NOT BETWEEN 1 AND 32 THEN RETURN invalid; END IF;
    plan := ARRAY(SELECT jsonb_array_elements_text(body->'task_ids')::bigint);
    IF (SELECT count(DISTINCT id) FROM unnest(plan) id WHERE id > 0) <> cardinality(plan)
        THEN RETURN invalid; END IF;
    PERFORM id FROM tasks WHERE id = ANY(plan) AND tenant_id = p_tenant
      AND created_by_subject_id = p_owner ORDER BY id FOR SHARE;
    IF (SELECT count(*) FROM tasks WHERE id = ANY(plan) AND tenant_id = p_tenant
          AND created_by_subject_id = p_owner) <> cardinality(plan)
      THEN RETURN '{"error":"not_found"}'; END IF;
    INSERT INTO task_goals(tenant_id,owner_id,source_request,outcome,task_ids,deadline,
                           check_interval_seconds,max_checks)
      VALUES (p_tenant,p_owner,body->>'source_request',body->>'outcome',plan,
        (body->>'deadline')::timestamptz,(body->>'check_interval_seconds')::int,
        (body->>'max_checks')::int) RETURNING * INTO g;
  ELSIF op = 'claim' THEN
    SELECT * INTO g FROM task_goals
      WHERE tenant_id = p_tenant AND owner_id = p_owner AND state = 'active'
        AND next_check_at <= statement_timestamp()
      ORDER BY next_check_at, goal_id LIMIT 1 FOR UPDATE SKIP LOCKED;
    IF NOT FOUND THEN RETURN '{"idle":true}'; END IF;
    IF g.attempts >= 3 OR g.checks_used >= g.max_checks THEN
      g.state := 'failed';
      g.failure_reason := CASE WHEN g.attempts >= 3 THEN 'worker_timeout'
                               ELSE 'budget_exhausted' END;
      notice := 'failed';
      changed := true;
    ELSE
      -- Charge on claim including crashes. A replacement receives a fresh fence.
      UPDATE task_goals SET lease_id = gen_random_uuid(),
        lease_until = clock_timestamp() + interval '30 seconds',
        next_check_at = clock_timestamp() + interval '30 seconds'
          + interval '1 second' * (power(2, attempts) + random()),
        checks_used = checks_used + 1, attempts = attempts + 1
        WHERE goal_id = g.goal_id RETURNING * INTO g;
      RETURN jsonb_build_object('goal_id',g.goal_id,'lease_id',g.lease_id);
    END IF;
  ELSE
    SELECT * INTO g FROM task_goals
      WHERE tenant_id = p_tenant AND owner_id = p_owner AND goal_id = (body->>'goal_id')::uuid
      FOR UPDATE;
    IF NOT FOUND THEN RETURN '{"error":"not_found"}'; END IF;
    IF op = 'get' THEN
      RETURN task_goal_snapshot(g) || jsonb_build_object('notifications', COALESCE((
        SELECT jsonb_agg(to_jsonb(n) ORDER BY n.version DESC) FROM (
          SELECT version, kind, done_count, created_at FROM task_goal_notifications
          WHERE goal_id = g.goal_id ORDER BY version DESC LIMIT 25
        ) n), '[]'::jsonb));
    END IF;
    IF op = 'checkpoint' THEN
      IF g.last_checkpoint = (body->>'lease_id')::uuid THEN RETURN task_goal_snapshot(g); END IF;
      IF g.lease_id IS NULL OR g.lease_id IS DISTINCT FROM (body->>'lease_id')::uuid
          OR g.lease_until <= clock_timestamp() THEN RETURN conflict; END IF;
    ELSIF g.version IS DISTINCT FROM (body->>'version')::bigint THEN
      RETURN conflict;
    END IF;
    IF g.state <> 'active' AND NOT (g.state = 'paused' AND op IN ('resume','cancel'))
      THEN RETURN conflict; END IF;

    CASE op
      WHEN 'pause' THEN g.state := 'paused'; changed := true;
      WHEN 'cancel' THEN g.state := 'cancelled'; changed := true;
      WHEN 'resume' THEN
        IF g.state <> 'paused' THEN RETURN conflict; END IF;
        g.state := 'active';
        changed := true;
      WHEN 'update' THEN
        g.outcome := body->>'outcome';
        g.deadline := (body->>'deadline')::timestamptz;
        changed := true;
      WHEN 'propose', 'approve' THEN
        task := (body->>'task_id')::bigint;
        IF task IS NULL OR NOT task = ANY(g.task_ids) THEN RETURN invalid; END IF;
        SELECT updated_at INTO task_stamp FROM tasks WHERE id = task AND tenant_id = p_tenant
          AND created_by_subject_id = p_owner AND status <> 'done' FOR UPDATE;
        IF NOT FOUND THEN RETURN conflict; END IF;
        IF op = 'propose' THEN
          g.approval_id := gen_random_uuid();
          g.approval_task := task;
          g.approval_task_updated := task_stamp;
          g.approval_expires := clock_timestamp() + interval '5 minutes';
        ELSE
          IF g.approval_id IS NULL OR g.approval_id IS DISTINCT FROM (body->>'approval_id')::uuid
             OR g.approval_task IS DISTINCT FROM task
             OR g.approval_task_updated IS DISTINCT FROM task_stamp
             OR body->>'confirmation' IS DISTINCT FROM 'MARK_TASK_DONE'
            THEN RETURN conflict; END IF;
          IF g.approval_expires <= clock_timestamp() THEN RETURN '{"error":"expired"}'; END IF;
          UPDATE tasks SET status = 'done' WHERE id = task AND tenant_id = p_tenant
            AND created_by_subject_id = p_owner;
        END IF;
        changed := true;
      WHEN 'checkpoint', 'complete' THEN
        -- Read all facts in plan order. A deleted task is a blocker, never a success.
        PERFORM id FROM tasks WHERE id = ANY(g.task_ids) AND tenant_id = p_tenant
          AND created_by_subject_id = p_owner ORDER BY id FOR SHARE;
        SELECT COALESCE(array_agg(p.id ORDER BY p.pos) FILTER (WHERE t.status = 'done'), '{}'),
               bool_or(t.id IS NULL)
          INTO done, missing
          FROM unnest(g.task_ids) WITH ORDINALITY p(id,pos)
          LEFT JOIN tasks t ON t.id = p.id AND t.tenant_id = p_tenant
            AND t.created_by_subject_id = p_owner;
        IF op = 'checkpoint' THEN
          IF g.lease_until <= clock_timestamp() THEN RETURN conflict; END IF;
          g.last_checkpoint := g.lease_id;
        END IF;
        IF done = g.task_ids THEN
          g.state := 'completed';
          notice := 'completed';
        ELSIF op = 'complete' THEN
          RETURN conflict;
        ELSIF g.checks_used >= g.max_checks THEN
          g.state := 'failed';
          g.failure_reason := 'budget_exhausted';
          notice := 'failed';
        ELSE
          issue := CASE WHEN missing THEN 'missing_task'
                        WHEN g.deadline <= clock_timestamp() THEN 'overdue' END;
          IF issue IS NOT NULL AND g.blocker IS DISTINCT FROM issue THEN
            notice := 'blocked';
          ELSIF done <> g.done_ids OR issue IS DISTINCT FROM g.blocker THEN
            notice := 'progress';
          END IF;
        END IF;
        g.blocker := issue;
        g.done_ids := done;
        changed := notice IS NOT NULL;
    END CASE;
  END IF;

  IF op <> 'create' THEN
    IF changed AND op <> 'propose' THEN
      g.approval_id := NULL;
      g.approval_task := NULL;
      g.approval_task_updated := NULL;
      g.approval_expires := NULL;
    END IF;
    UPDATE task_goals SET
      state = g.state, version = g.version + changed::int,
      outcome = g.outcome, deadline = g.deadline, done_ids = g.done_ids,
      blocker = g.blocker, failure_reason = g.failure_reason,
      approval_id = g.approval_id, approval_task = g.approval_task,
      approval_expires = g.approval_expires, approval_task_updated = g.approval_task_updated,
      lease_id = NULL, lease_until = NULL, attempts = 0, last_checkpoint = g.last_checkpoint,
      next_check_at = CASE
        WHEN g.state <> 'active' THEN NULL
        WHEN op = 'checkpoint' THEN
          clock_timestamp() + make_interval(secs => g.check_interval_seconds)
        ELSE clock_timestamp() END,
      updated_at = clock_timestamp()
    WHERE goal_id = g.goal_id RETURNING * INTO g;
    IF notice IS NOT NULL THEN
      INSERT INTO task_goal_notifications(goal_id,version,kind,done_count)
        VALUES (g.goal_id,g.version,notice,cardinality(g.done_ids));
    END IF;
    IF op = 'claim' THEN RETURN '{"idle":true}'; END IF;
  END IF;

  response := task_goal_snapshot(g);
  IF k IS NOT NULL THEN
    INSERT INTO task_goal_receipts(tenant_id,owner_id,request_key,goal_id,operation,payload,result)
      VALUES (p_tenant,p_owner,k,g.goal_id,op,body,response);
  END IF;
  RETURN response;
EXCEPTION WHEN data_exception OR check_violation OR not_null_violation THEN
  RETURN invalid;
END
$$;

REVOKE ALL ON FUNCTION task_goal_command(UUID, UUID, TEXT, JSONB) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION task_goal_command(UUID, UUID, TEXT, JSONB) TO productivity_app;
