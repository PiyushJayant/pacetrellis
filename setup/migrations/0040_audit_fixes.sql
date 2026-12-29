-- Consolidated audit fixes on top of 0039_console_ux_enrichment.sql.
-- Preserves reviewed baseline 0001..0038 and applied migration 0039 unchanged.

-- 1. Single shared helper to enrich workflow snapshots with task titles.
CREATE OR REPLACE FUNCTION public.workflow_enriched_snapshot(
  t uuid, u uuid, r workflow_runs
) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp SET timezone = 'UTC' AS $$
DECLARE
  result jsonb;
  steps_enriched jsonb;
BEGIN
  result := workflow_snapshot(r);
  IF jsonb_typeof(result->'steps') = 'array' THEN
    SELECT COALESCE(jsonb_agg(
      step.val || CASE
        WHEN tk.title IS NOT NULL THEN jsonb_build_object('title', left(tk.title, 180))
        ELSE '{}'::jsonb
      END
      ORDER BY step.ord
    ), '[]'::jsonb)
    INTO steps_enriched
    FROM jsonb_array_elements(result->'steps') WITH ORDINALITY AS step(val, ord)
    LEFT JOIN tasks tk
      ON tk.id = (step.val->>'task_id')::bigint
     AND tk.tenant_id = t
     AND tk.created_by_subject_id = u;
    result := result || jsonb_build_object('steps', steps_enriched);
  END IF;
  RETURN result;
END
$$;
REVOKE ALL ON FUNCTION public.workflow_enriched_snapshot(uuid, uuid, workflow_runs) FROM PUBLIC, pacetrellis_app;

-- 2. Avoid redundant trigger cascade when workflow_retry already moved the run to active.
CREATE OR REPLACE FUNCTION public.cascade_workflow_state() RETURNS trigger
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
    WHERE goal_id=NEW.goal_id AND (
      (state IN ('active','paused') AND state IS DISTINCT FROM NEW.state)
      OR (state='failed' AND NEW.state IN ('cancelled','completed'))
    )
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
REVOKE ALL ON FUNCTION public.cascade_workflow_state() FROM PUBLIC;

-- 3. Reuse workflow_enriched_snapshot for workflow_get, workflow_start, workflow_retry, and workflow_finish.
CREATE OR REPLACE FUNCTION public.workflow_command(t uuid, u uuid, op text, p jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp SET timezone = 'UTC' AS $$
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
  IF COALESCE(runtime_role(t, u), '') NOT IN ('member', 'owner', 'admin') THEN
    RETURN '{"error":"forbidden"}';
  END IF;
  IF op IS NULL OR op NOT IN ('workflow_start', 'workflow_get', 'workflow_claim',
    'workflow_finish', 'workflow_retry') OR jsonb_typeof(p) IS DISTINCT FROM 'object'
    OR p ?| ARRAY['tenant_id', 'owner_id', 'subject_id'] THEN RETURN invalid; END IF;
  IF op = 'workflow_start' THEN
    gid := (p->>'goal_id')::uuid;
  ELSE
    rid := (p->>'run_id')::uuid;
    SELECT goal_id INTO gid FROM workflow_runs WHERE run_id = rid AND tenant_id = t AND owner_id = u;
    IF NOT FOUND THEN RETURN '{"error":"not_found"}'; END IF;
  END IF;
  IF op = 'workflow_claim' THEN
    SELECT * INTO g FROM task_goals WHERE goal_id = gid AND tenant_id = t AND owner_id = u
      FOR UPDATE SKIP LOCKED;
    IF NOT FOUND THEN RETURN idle; END IF;
  ELSE
    SELECT * INTO g FROM task_goals WHERE goal_id = gid AND tenant_id = t AND owner_id = u FOR UPDATE;
    IF NOT FOUND THEN RETURN '{"error":"not_found"}'; END IF;
  END IF;
  SELECT * INTO r FROM workflow_runs WHERE goal_id = gid FOR UPDATE;
  IF op = 'workflow_get' THEN
    RETURN workflow_enriched_snapshot(t, u, r);
  END IF;
  IF op <> 'workflow_claim' THEN
    k := CASE WHEN op = 'workflow_finish' THEN (p->>'lease_id')::uuid ELSE (p->>'key')::uuid END;
    IF k IS NULL THEN RETURN invalid; END IF;
    SELECT * INTO old_receipt FROM workflow_receipts WHERE run_id = r.run_id AND request_key = k;
    IF FOUND THEN
      IF old_receipt.payload <> p OR old_receipt.operation <> op THEN RETURN conflict; END IF;
      RETURN old_receipt.response;
    END IF;
  END IF;
  IF g.state <> 'active' AND NOT (op = 'workflow_retry' AND g.state = 'paused' AND r.state = 'failed') THEN
    IF op = 'workflow_claim' THEN RETURN idle; END IF;
    RETURN conflict;
  END IF;
  IF op = 'workflow_start' THEN
    IF r.run_id IS NOT NULL OR g.lease_until > clock_timestamp() THEN RETURN conflict; END IF;
    IF jsonb_typeof(p->'steps') IS DISTINCT FROM 'array'
       OR jsonb_array_length(p->'steps') <> cardinality(g.task_ids)
       OR EXISTS (SELECT 1 FROM jsonb_array_elements(p->'steps') n
         WHERE jsonb_typeof(n->'depends_on') IS DISTINCT FROM 'array'
           OR jsonb_array_length(n->'depends_on') > 31)
      THEN RETURN invalid; END IF;
    IF (SELECT count(*) FROM tasks WHERE tenant_id = t AND created_by_subject_id = u
         AND id = ANY(g.task_ids)) <> cardinality(g.task_ids) THEN RETURN conflict; END IF;
    INSERT INTO workflow_runs(goal_id, tenant_id, owner_id, max_parallel, max_attempts)
      VALUES(gid, t, u, (p->>'max_parallel')::int, (p->>'max_attempts')::int)
      RETURNING * INTO r;
    UPDATE task_goals SET next_check_at = clock_timestamp(), lease_id = NULL, lease_until = NULL
      WHERE goal_id = gid;
    rid := r.run_id;
    INSERT INTO workflow_steps(run_id, task_id, position, depends_on)
      SELECT rid, (n->>'task_id')::bigint, pos,
        ARRAY(SELECT jsonb_array_elements_text(n->'depends_on')::bigint)
      FROM jsonb_array_elements(p->'steps') WITH ORDINALITY nodes(n, pos);
    IF EXISTS(SELECT 1 FROM workflow_steps s WHERE run_id = rid AND
        (NOT task_id = ANY(g.task_ids) OR NOT depends_on <@ g.task_ids OR
        cardinality(depends_on) <> (SELECT count(DISTINCT dep) FROM unnest(depends_on) dep))) THEN
      RAISE check_violation;
    END IF;
    LOOP
      previous_count := cardinality(resolved);
      SELECT array_agg(task_id) INTO ready FROM workflow_steps
        WHERE run_id = rid AND depends_on <@ resolved AND NOT task_id = ANY(resolved);
      resolved := resolved || COALESCE(ready, '{}');
      EXIT WHEN cardinality(resolved) = cardinality(g.task_ids);
      IF cardinality(resolved) = previous_count THEN RAISE check_violation; END IF;
    END LOOP;
  ELSIF op = 'workflow_retry' THEN
    IF r.state <> 'failed' OR r.version IS DISTINCT FROM (p->>'version')::bigint
      OR r.retries >= 2 OR g.checks_used >= g.max_checks THEN RETURN conflict; END IF;
    UPDATE workflow_steps SET state = 'pending', attempts = 0, next_check_at = clock_timestamp()
      WHERE run_id = rid AND state <> 'completed';
    UPDATE workflow_runs SET state = 'active', failure_reason = NULL, retries = retries + 1,
      version = version + 1, updated_at = clock_timestamp() WHERE run_id = rid RETURNING * INTO r;
    UPDATE task_goals SET state = 'active', next_check_at = clock_timestamp(),
      version = version + 1, updated_at = clock_timestamp() WHERE goal_id = gid;
  ELSIF op = 'workflow_claim' THEN
    IF r.state <> 'active' THEN RETURN idle; END IF;
    IF g.checks_used >= g.max_checks AND NOT EXISTS(
      SELECT 1 FROM workflow_steps WHERE run_id = rid AND lease_until > clock_timestamp()
    ) THEN failed := 'budget_exhausted';
    ELSIF EXISTS(SELECT 1 FROM workflow_steps WHERE run_id = rid AND state = 'running'
      AND lease_until <= clock_timestamp() AND attempts >= r.max_attempts)
      THEN failed := 'worker_timeout';
    END IF;
    IF failed IS NOT NULL THEN
      UPDATE workflow_steps SET state = 'failed', lease_id = NULL, lease_until = NULL, next_check_at = NULL
        WHERE run_id = rid AND state <> 'completed';
      UPDATE workflow_runs SET state = 'failed', failure_reason = failed, version = version + 1,
        updated_at = clock_timestamp() WHERE run_id = rid;
      UPDATE task_goals SET state = CASE WHEN r.retries < 2 AND g.checks_used < g.max_checks
          THEN 'paused' ELSE 'failed' END,
        failure_reason = CASE WHEN r.retries >= 2 OR g.checks_used >= g.max_checks THEN failed END,
        lease_id = NULL, lease_until = NULL, next_check_at = NULL, approval_id = NULL, approval_task = NULL,
        approval_task_updated = NULL, approval_expires = NULL, version = version + 1, updated_at = clock_timestamp()
        WHERE goal_id = gid RETURNING * INTO g;
      INSERT INTO task_goal_notifications(goal_id, version, kind, done_count)
        VALUES(gid, g.version, CASE WHEN g.state = 'paused' THEN 'blocked' ELSE 'failed' END,
          cardinality(g.done_ids));
      RETURN idle;
    END IF;
    IF g.checks_used >= g.max_checks THEN RETURN idle; END IF;
    SELECT r.max_parallel - count(*) INTO capacities FROM workflow_steps
      WHERE run_id = rid AND lease_until > clock_timestamp();
    SELECT array_agg(task_id ORDER BY position) INTO ready FROM (
      SELECT task_id, position FROM workflow_steps s WHERE run_id = rid
        AND next_check_at <= clock_timestamp()
        AND (lease_id IS NULL OR lease_until <= clock_timestamp())
        AND NOT EXISTS(SELECT 1 FROM workflow_steps parent WHERE parent.run_id = rid
          AND parent.task_id = ANY(s.depends_on) AND parent.state <> 'completed')
      ORDER BY position LIMIT capacities
    ) eligible;
    IF ready IS NULL THEN RETURN idle; END IF;
    token := gen_random_uuid();
    UPDATE workflow_steps SET lease_id = token, lease_until = clock_timestamp() + interval '30 seconds',
      state = 'running', attempts = attempts + 1,
      next_check_at = clock_timestamp() + interval '30 seconds'
        + interval '1 second' * (power(2, attempts) + random())
      WHERE run_id = rid AND task_id = ANY(ready);
    UPDATE task_goals SET checks_used = checks_used + 1 WHERE goal_id = gid;
    UPDATE workflow_runs SET batches_used = batches_used + 1, version = version + 1,
      updated_at = clock_timestamp() WHERE run_id = rid;
    RETURN jsonb_build_object('run_id', rid, 'lease_id', token, 'task_ids', ready);
  ELSE
    IF r.state <> 'active' THEN RETURN conflict; END IF;
    PERFORM id FROM tasks WHERE id = ANY(g.task_ids) AND tenant_id = t AND created_by_subject_id = u
      ORDER BY id FOR SHARE;
    IF NOT EXISTS(SELECT 1 FROM workflow_steps WHERE run_id = rid AND lease_id = k)
      OR EXISTS(SELECT 1 FROM workflow_steps WHERE run_id = rid AND lease_id = k
        AND lease_until <= clock_timestamp()) THEN RETURN conflict; END IF;
    WITH facts AS (
      SELECT s.task_id, COALESCE(a.status, 'missing') AS status
      FROM workflow_steps s LEFT JOIN tasks a ON a.id = s.task_id AND a.tenant_id = t
        AND a.created_by_subject_id = u
      WHERE s.run_id = rid AND (s.lease_id = k OR s.state = 'completed')
    )
    UPDATE workflow_steps s SET lease_id = NULL, lease_until = NULL,
      attempts = CASE WHEN f.status = 'done' THEN s.attempts ELSE 0 END,
      state = CASE WHEN f.status = 'done' THEN 'completed' ELSE 'waiting' END,
      next_check_at = CASE WHEN f.status <> 'done' THEN
        clock_timestamp() + make_interval(secs => g.check_interval_seconds) END,
      output = jsonb_build_object('status', f.status, 'observed_at', clock_timestamp())
      FROM facts f WHERE s.run_id = rid AND s.task_id = f.task_id;
    UPDATE workflow_runs SET version = version + 1, updated_at = clock_timestamp()
      WHERE run_id = rid RETURNING * INTO r;
    IF NOT EXISTS(SELECT 1 FROM workflow_steps WHERE run_id = rid AND state <> 'completed') THEN
      result := task_goal_command(t, u, 'complete', jsonb_build_object('goal_id', gid,
        'version', g.version, 'key', gen_random_uuid()));
      IF result ? 'error' THEN RAISE EXCEPTION 'workflow join failed'; END IF;
      SELECT * INTO r FROM workflow_runs WHERE run_id = rid;
    END IF;
  END IF;
  result := workflow_enriched_snapshot(t, u, r);
  INSERT INTO workflow_receipts VALUES(rid, k, op, p, result);
  RETURN result;
EXCEPTION WHEN check_violation OR unique_violation OR data_exception OR not_null_violation
  THEN RETURN invalid;
END
$$;
REVOKE ALL ON FUNCTION public.workflow_command(uuid, uuid, text, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.workflow_command(uuid, uuid, text, jsonb) TO pacetrellis_app;

-- 4. Validate JSON shape and UUID casts inside invitation_command and skill_command.
CREATE OR REPLACE FUNCTION public.invitation_command(op text, p jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp SET timezone = 'UTC' AS $$
DECLARE
  t uuid;
  u uuid;
  a uuid;
  k uuid;
  r text;
  actor_role text;
  pending membership_invitations%ROWTYPE;
  items jsonb;
BEGIN
  IF jsonb_typeof(p) IS DISTINCT FROM 'object' THEN
    RAISE EXCEPTION 'invalid invitation payload' USING ERRCODE = '22023';
  END IF;
  t := (p->>'tenant_id')::uuid;
  u := (p->>'target')::uuid;
  a := (p->>'actor')::uuid;
  k := (p->>'invitation_id')::uuid;
  r := p->>'role';
  IF op = 'list' THEN
    IF jsonb_typeof(p->'tenant_id') IS DISTINCT FROM 'string'
       OR jsonb_typeof(p->'actor') IS DISTINCT FROM 'string'
       OR p - ARRAY['tenant_id', 'actor'] <> '{}'::jsonb THEN
      RAISE EXCEPTION 'invalid invitation list payload' USING ERRCODE = '22023';
    END IF;
    actor_role := tenant_actor_role(t, a);
    IF COALESCE(actor_role, '') NOT IN ('owner', 'admin') THEN
      RAISE EXCEPTION 'tenant administration is not authorized' USING ERRCODE = '42501';
    END IF;
    SELECT COALESCE(jsonb_agg(row_json ORDER BY expires_at, invitation_id), '[]'::jsonb)
    INTO items
    FROM (
      SELECT i.expires_at, i.invitation_id, jsonb_build_object(
        'invitation_id', i.invitation_id,
        'target', i.target,
        'role', i.role,
        'actor', i.actor,
        'created_at', i.created_at,
        'expires_at', i.expires_at
      ) AS row_json
      FROM membership_invitations i
      WHERE i.tenant_id = t
        AND i.expires_at > clock_timestamp()
        AND (actor_role = 'owner' OR i.actor = a)
      ORDER BY i.expires_at, i.invitation_id
      LIMIT 200
    ) bounded;
    RETURN jsonb_build_object('invitations', items);
  ELSIF op = 'issue' THEN
    PERFORM guard_membership_change(t, a, u, 'provision', r);
    IF EXISTS (SELECT FROM tenant_memberships WHERE tenant_id = t AND subject_id = u
        AND status = 'active') THEN
      RAISE EXCEPTION 'already active' USING ERRCODE = '42501';
    END IF;
    DELETE FROM membership_invitations WHERE invitation_id IN (
      SELECT invitation_id FROM membership_invitations WHERE expires_at <= clock_timestamp()
        ORDER BY expires_at LIMIT 100 FOR UPDATE SKIP LOCKED
    );
    DELETE FROM membership_invitations WHERE tenant_id = t AND target = u;
    INSERT INTO membership_invitations(tenant_id, actor, target, role)
      VALUES(t, a, u, r) RETURNING * INTO pending;
    RETURN jsonb_build_object('invitation_id', pending.invitation_id,
      'expires_at', pending.expires_at, 'role', pending.role);
  ELSIF op = 'cancel' THEN
    PERFORM 1 FROM tenants WHERE id = t FOR NO KEY UPDATE;
    DELETE FROM membership_invitations
      WHERE tenant_id = t AND invitation_id = k AND
        (tenant_actor_role(t, a) = 'owner' OR (actor = a AND tenant_actor_role(t, a) = 'admin'));
    IF NOT FOUND THEN
      RAISE EXCEPTION 'invalid invitation' USING ERRCODE = '42501';
    END IF;
    RETURN '{"status":"cancelled"}';
  ELSIF op IN ('prepare', 'accept') THEN
    SELECT * INTO pending FROM membership_invitations WHERE invitation_id = k AND target = u;
    IF NOT FOUND THEN
      RAISE EXCEPTION 'invalid invitation' USING ERRCODE = '42501';
    END IF;
    PERFORM guard_membership_change(
      pending.tenant_id, pending.actor, u, 'provision', pending.role
    );
    PERFORM 1 FROM membership_invitations
      WHERE invitation_id = k AND target = u AND expires_at > clock_timestamp() FOR UPDATE;
    IF NOT FOUND OR EXISTS (SELECT FROM tenant_memberships
        WHERE tenant_id = pending.tenant_id AND subject_id = u AND status = 'active') THEN
      RAISE EXCEPTION 'invalid invitation' USING ERRCODE = '42501';
    END IF;
    IF op = 'prepare' THEN
      RETURN jsonb_build_object('tenant_id', pending.tenant_id, 'role', pending.role);
    END IF;
    IF pending.tenant_id IS DISTINCT FROM t OR pending.role IS DISTINCT FROM r
      OR COALESCE((p->>'authenticated_at')::bigint, 0) < floor(extract(epoch FROM pending.created_at))
      OR (p->>'authenticated_at')::bigint >= extract(epoch FROM pending.expires_at) THEN
      RAISE EXCEPTION 'claim mismatch' USING ERRCODE = '42501';
    END IF;
    PERFORM provision_tenant_member(t, pending.actor, u, p->>'issuer', p->>'external_subject', r);
    UPDATE tenant_memberships SET claim_id = k,
      valid_since = (p->>'authenticated_at')::bigint
      WHERE tenant_id = t AND subject_id = u;
    RETURN '{"status":"active"}';
  END IF;
  RAISE EXCEPTION 'invalid invitation operation' USING ERRCODE = '22023';
EXCEPTION WHEN data_exception THEN
  RAISE EXCEPTION 'invalid invitation payload' USING ERRCODE = '22023';
END
$$;
REVOKE ALL ON FUNCTION public.invitation_command(text, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.invitation_command(text, jsonb) TO pacetrellis_app;

CREATE OR REPLACE FUNCTION public.skill_command(t uuid, u uuid, op text, p jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
  selected text;
  graph jsonb;
  began jsonb;
  ids bigint[];
  gid uuid;
BEGIN
  IF COALESCE(runtime_role(t, u), '') NOT IN ('owner', 'admin', 'member') THEN
    RETURN '{"error":"forbidden"}';
  END IF;
  IF jsonb_typeof(p) IS DISTINCT FROM 'object' THEN
    RETURN '{"error":"invalid"}';
  END IF;
  selected := p->>'skill';
  IF op IS DISTINCT FROM 'skill_launch' OR selected IS NULL
      OR selected NOT IN ('learning-sequence/v1', 'parallel-review/v1')
      OR jsonb_typeof(p->'goal_id') IS DISTINCT FROM 'string'
      OR p - ARRAY['skill', 'key', 'goal_id'] <> '{}'::jsonb THEN
    RETURN '{"error":"invalid"}';
  END IF;
  gid := (p->>'goal_id')::uuid;
  SELECT task_ids INTO ids FROM task_goals WHERE goal_id = gid AND tenant_id = t AND owner_id = u
    FOR UPDATE;
  IF NOT FOUND THEN RETURN '{"error":"not_found"}'; END IF;
  SELECT jsonb_agg(jsonb_build_object('task_id', ids[i], 'depends_on',
      CASE WHEN i = 1 THEN ARRAY[]::bigint[]
           WHEN selected = 'learning-sequence/v1' THEN ARRAY[ids[i - 1]]
           WHEN i = cardinality(ids) THEN ids[1:i - 1] ELSE ARRAY[]::bigint[] END)
      ORDER BY i) INTO graph FROM generate_subscripts(ids, 1) i;
  began := workflow_command(t, u, 'workflow_start', p || jsonb_build_object(
    'steps', graph, 'max_attempts', 3, 'max_parallel',
    CASE WHEN selected = 'learning-sequence/v1' THEN 1 ELSE 2 END));
  IF began ? 'error' THEN RETURN began; END IF;
  UPDATE workflow_runs SET skill = selected WHERE goal_id = gid AND skill IS NULL;
  RETURN began || jsonb_build_object('skill', selected);
EXCEPTION WHEN data_exception THEN
  RETURN '{"error":"invalid"}';
END
$$;
REVOKE ALL ON FUNCTION public.skill_command(uuid, uuid, text, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.skill_command(uuid, uuid, text, jsonb) TO pacetrellis_app;

-- 5. Fix NULL three-valued logic bypass in analytics export token writers.
CREATE OR REPLACE FUNCTION public.apply_activity_export_tokens(p_updates JSONB)
RETURNS BIGINT
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
DECLARE updated_count BIGINT;
BEGIN
  IF jsonb_typeof(p_updates) IS DISTINCT FROM 'array' OR jsonb_array_length(p_updates) > 10000 THEN
    RAISE EXCEPTION 'invalid export batch' USING ERRCODE = '22023';
  END IF;
  IF EXISTS (
    SELECT 1 FROM jsonb_to_recordset(p_updates) AS x(
      event_id BIGINT, tenant_token TEXT, subject_token TEXT
    )
    WHERE x.event_id IS NULL
      OR x.tenant_token IS NULL OR x.tenant_token !~ '^[0-9a-f]{64}$'
      OR x.subject_token IS NULL OR x.subject_token !~ '^[0-9a-f]{64}$'
  ) THEN
    RAISE EXCEPTION 'invalid export token' USING ERRCODE = '22023';
  END IF;
  UPDATE activity_events e
  SET tenant_token = x.tenant_token, subject_token = x.subject_token
  FROM jsonb_to_recordset(p_updates) AS x(
    event_id BIGINT, tenant_token TEXT, subject_token TEXT
  )
  WHERE e.id = x.event_id;
  GET DIAGNOSTICS updated_count = ROW_COUNT;
  RETURN updated_count;
END
$$;
REVOKE ALL ON FUNCTION public.apply_activity_export_tokens(JSONB) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.apply_activity_export_tokens(JSONB) TO pacetrellis_privacy;

CREATE OR REPLACE FUNCTION public.apply_activity_subject_tokens(p_updates JSONB)
RETURNS BIGINT
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
DECLARE updated_count BIGINT;
BEGIN
  IF jsonb_typeof(p_updates) IS DISTINCT FROM 'array' OR jsonb_array_length(p_updates) > 10000 THEN
    RAISE EXCEPTION 'invalid pseudonymization batch' USING ERRCODE = '22023';
  END IF;
  IF EXISTS (
    SELECT 1 FROM jsonb_to_recordset(p_updates) AS x(event_id BIGINT, token TEXT)
    WHERE x.event_id IS NULL OR x.token IS NULL OR x.token !~ '^[0-9a-f]{64}$'
  ) THEN
    RAISE EXCEPTION 'invalid pseudonymization token' USING ERRCODE = '22023';
  END IF;
  UPDATE activity_events e SET subject_token = x.token
  FROM jsonb_to_recordset(p_updates) AS x(event_id BIGINT, token TEXT)
  WHERE e.id = x.event_id AND e.subject_token IS NULL;
  GET DIAGNOSTICS updated_count = ROW_COUNT;
  RETURN updated_count;
END
$$;
REVOKE ALL ON FUNCTION public.apply_activity_subject_tokens(JSONB) FROM PUBLIC, pacetrellis_privacy;

-- 6. Revoke superseded unbounded 1-arg export listing overload.
REVOKE EXECUTE ON FUNCTION public.list_pending_analytics_export(INTEGER) FROM pacetrellis_privacy;

-- 7. Add missing retention/invitation indexes and drop duplicate activity index.
CREATE INDEX IF NOT EXISTS dispatch_jobs_finished_at_idx
  ON dispatch_jobs (finished_at) WHERE finished_at IS NOT NULL;
CREATE INDEX IF NOT EXISTS task_goals_terminal_updated_at_idx
  ON task_goals (updated_at) WHERE state IN ('completed', 'cancelled', 'failed');
CREATE INDEX IF NOT EXISTS membership_invitations_tenant_expiry_idx
  ON membership_invitations (tenant_id, expires_at, invitation_id);
DROP INDEX IF EXISTS activity_events_tenant_occurred_at_idx;
