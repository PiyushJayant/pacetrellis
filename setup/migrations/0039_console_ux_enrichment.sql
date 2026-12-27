-- Latest canonical console, invitation, approval, and workflow RPC definitions.
-- Adds goal task lists, owner-scoped note reads, pending invitation listing,
-- resolved approval targets, and workflow step titles in place via CREATE OR REPLACE.

CREATE OR REPLACE FUNCTION public.console_command(t uuid, u uuid, op text, p jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp SET timezone = 'UTC' AS $$
DECLARE
  before_id bigint;
  gid uuid;
  nid bigint;
  goal_row task_goals%ROWTYPE;
  note_row notes%ROWTYPE;
  result jsonb;
BEGIN
  IF COALESCE(runtime_role(t, u), '') NOT IN ('member', 'admin', 'owner') THEN
    RETURN '{"error":"forbidden"}';
  END IF;
  IF jsonb_typeof(p) IS DISTINCT FROM 'object' THEN
    RETURN '{"error":"invalid"}';
  END IF;

  IF op = 'console_overview' THEN
    IF p IS DISTINCT FROM '{}'::jsonb THEN
      RETURN '{"error":"invalid"}';
    END IF;
    WITH selected AS (
      SELECT goal_id, outcome, state, version, deadline, cardinality(done_ids) AS done_count,
        cardinality(task_ids) AS total, blocker, max_checks - checks_used AS checks_left, updated_at
      FROM task_goals WHERE tenant_id = t AND owner_id = u
      ORDER BY (state = 'active') DESC, CASE WHEN state = 'active' THEN deadline END,
        updated_at DESC, goal_id LIMIT 100
    )
    SELECT COALESCE(jsonb_agg(jsonb_build_object(
      'goal_id', g.goal_id, 'outcome', g.outcome, 'state', g.state, 'version', g.version,
      'deadline', g.deadline, 'done_count', g.done_count, 'total', g.total, 'blocker', g.blocker,
      'checks_left', g.checks_left, 'run_id', r.run_id)
      ORDER BY (g.state = 'active') DESC, CASE WHEN g.state = 'active' THEN g.deadline END,
        g.updated_at DESC, g.goal_id), '[]'::jsonb)
    INTO result FROM selected g LEFT JOIN workflow_runs r
      ON r.goal_id = g.goal_id AND r.tenant_id = t AND r.owner_id = u;
    RETURN jsonb_build_object('goals', result, 'updated_at', clock_timestamp());
  END IF;

  IF op = 'console_tasks' THEN
    IF p - 'before_id' <> '{}'::jsonb
       OR (p ? 'before_id' AND (jsonb_typeof(p->'before_id') <> 'number'
           OR p->>'before_id' !~ '^[1-9][0-9]{0,15}$')) THEN
      RETURN '{"error":"invalid"}';
    END IF;
    before_id := (p->>'before_id')::bigint;
    IF before_id > 9007199254740991 THEN RETURN '{"error":"invalid"}'; END IF;
    WITH candidates AS (
      SELECT id, left(title, 180) AS title, status FROM tasks
        WHERE tenant_id = t AND created_by_subject_id = u AND status <> 'done'
          AND id BETWEEN 1 AND COALESCE(before_id - 1, 9007199254740991)
        ORDER BY id DESC LIMIT 21
    ), ranked AS (
      SELECT *, row_number() OVER (ORDER BY id DESC) AS pos FROM candidates
    )
    SELECT jsonb_build_object(
      'tasks', COALESCE(jsonb_agg(jsonb_build_object(
        'task_id', id, 'title', title, 'status', status
      ) ORDER BY id DESC) FILTER (WHERE pos <= 20), '[]'::jsonb),
      'next_before_id', CASE WHEN count(*) > 20 THEN min(id) FILTER (WHERE pos <= 20) END
    ) INTO result FROM ranked;
    RETURN result;
  END IF;

  IF op = 'console_goal_tasks' THEN
    IF p - 'goal_id' <> '{}'::jsonb
       OR jsonb_typeof(p->'goal_id') IS DISTINCT FROM 'string'
       OR p->>'goal_id' !~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' THEN
      RETURN '{"error":"invalid"}';
    END IF;
    gid := (p->>'goal_id')::uuid;
    SELECT * INTO goal_row FROM task_goals
      WHERE goal_id = gid AND tenant_id = t AND owner_id = u;
    IF NOT FOUND THEN RETURN '{"error":"not_found"}'; END IF;
    SELECT COALESCE(jsonb_agg(jsonb_build_object(
      'task_id', g.tid,
      'title', left(tk.title, 180),
      'status', COALESCE(tk.status, 'missing')
    ) ORDER BY g.ord), '[]'::jsonb)
    INTO result
    FROM unnest(goal_row.task_ids) WITH ORDINALITY AS g(tid, ord)
    LEFT JOIN tasks tk
      ON tk.id = g.tid AND tk.tenant_id = t AND tk.created_by_subject_id = u;
    RETURN jsonb_build_object('goal_id', goal_row.goal_id, 'tasks', result);
  END IF;

  IF op = 'console_note_get' THEN
    IF p - 'note_id' <> '{}'::jsonb
       OR jsonb_typeof(p->'note_id') IS DISTINCT FROM 'number'
       OR p->>'note_id' !~ '^[1-9][0-9]{0,15}$' THEN
      RETURN '{"error":"invalid"}';
    END IF;
    nid := (p->>'note_id')::bigint;
    IF nid > 9007199254740991 THEN RETURN '{"error":"invalid"}'; END IF;
    SELECT * INTO note_row FROM notes
      WHERE id = nid AND tenant_id = t AND created_by_subject_id = u;
    IF NOT FOUND THEN RETURN '{"error":"not_found"}'; END IF;
    RETURN jsonb_build_object(
      'note_id', note_row.id,
      'title', left(note_row.title, 256),
      'content', left(note_row.content, 65536),
      'tags', left(note_row.tags, 1024),
      'created_at', note_row.created_at
    );
  END IF;

  RETURN '{"error":"invalid"}';
END
$$;
REVOKE ALL ON FUNCTION public.console_command(uuid, uuid, text, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.console_command(uuid, uuid, text, jsonb) TO pacetrellis_app;

CREATE OR REPLACE FUNCTION public.invitation_command(op text, p jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp SET timezone = 'UTC' AS $$
DECLARE
  t uuid := (p->>'tenant_id')::uuid;
  u uuid := (p->>'target')::uuid;
  a uuid := (p->>'actor')::uuid;
  k uuid := (p->>'invitation_id')::uuid;
  r text := p->>'role';
  actor_role text;
  pending membership_invitations%ROWTYPE;
  items jsonb;
BEGIN
  IF op = 'list' THEN
    IF jsonb_typeof(p) IS DISTINCT FROM 'object'
       OR jsonb_typeof(p->'tenant_id') IS DISTINCT FROM 'string'
       OR jsonb_typeof(p->'actor') IS DISTINCT FROM 'string' THEN
      RAISE EXCEPTION 'invalid invitation list payload' USING ERRCODE = '22023';
    END IF;
    actor_role := tenant_actor_role(t, a);
    IF COALESCE(actor_role, '') NOT IN ('owner', 'admin') THEN
      RAISE EXCEPTION 'tenant administration is not authorized' USING ERRCODE = '42501';
    END IF;
    SELECT COALESCE(jsonb_agg(jsonb_build_object(
      'invitation_id', i.invitation_id,
      'target', i.target,
      'role', i.role,
      'actor', i.actor,
      'created_at', i.created_at,
      'expires_at', i.expires_at
    ) ORDER BY i.expires_at, i.invitation_id), '[]'::jsonb)
    INTO items
    FROM membership_invitations i
    WHERE i.tenant_id = t
      AND i.expires_at > clock_timestamp()
      AND (actor_role = 'owner' OR i.actor = a);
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
END
$$;
REVOKE ALL ON FUNCTION public.invitation_command(text, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.invitation_command(text, jsonb) TO pacetrellis_app;

CREATE OR REPLACE FUNCTION public.action_command(t uuid, u uuid, op text, p jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp SET timezone = 'UTC' AS $$
DECLARE
  a action_approvals%ROWTYPE;
  verb text; selected bigint[]; desired text; current_revisions text[];
  target uuid; k uuid; decision text; affected int;
  invalid CONSTANT jsonb := '{"error":"invalid"}';
  conflict CONSTANT jsonb := '{"error":"conflict"}';
BEGIN
  IF COALESCE(runtime_role(t, u), '') NOT IN ('member', 'admin', 'owner') THEN
    RETURN '{"error":"forbidden"}';
  END IF;
  IF jsonb_typeof(p) IS DISTINCT FROM 'object' THEN RETURN invalid; END IF;
  IF op = 'action_list' THEN
    IF p <> '{}'::jsonb THEN RETURN invalid; END IF;
    RETURN jsonb_build_object('approvals', COALESCE((
      SELECT jsonb_agg(
        action_summary(s) || jsonb_build_object('targets', COALESCE((
          SELECT jsonb_agg(jsonb_build_object(
            'id', req.id,
            'title', resolved.title,
            'kind', resolved.kind
          ) ORDER BY req.ord)
          FROM unnest(s.ids) WITH ORDINALITY AS req(id, ord)
          LEFT JOIN LATERAL (
            SELECT left(tk.title, 180) AS title, 'task'::text AS kind
              FROM tasks tk
              WHERE s.operation IN ('delete_task', 'delete_tasks', 'update_task_status', 'update_tasks_status')
                AND tk.id = req.id AND tk.tenant_id = t AND tk.created_by_subject_id = u
            UNION ALL
            SELECT left(n.title, 180) AS title, 'note'::text AS kind
              FROM notes n
              WHERE s.operation IN ('delete_note', 'delete_notes')
                AND n.id = req.id AND n.tenant_id = t AND n.created_by_subject_id = u
            UNION ALL
            SELECT left(e.title, 180) AS title, 'event'::text AS kind
              FROM events e
              WHERE s.operation IN ('delete_event', 'delete_events')
                AND e.id = req.id AND e.tenant_id = t AND e.created_by_subject_id = u
            LIMIT 1
          ) resolved ON true
        ), '[]'::jsonb))
        ORDER BY s.expires_at, s.approval_id
      )
      FROM action_approvals s WHERE tenant_id = t AND owner_id = u AND state = 'pending'
        AND expires_at > clock_timestamp()
    ), '[]'::jsonb));
  END IF;
  -- Serialize decisions, idempotency keys and the outstanding proposal cap per owner.
  PERFORM pg_advisory_xact_lock(hashtextextended(t::text || u::text, 17));
  IF op = 'action_propose' THEN
    verb := p->>'operation';
    desired := p->>'status';
    IF p - ARRAY['operation', 'ids', 'status'] <> '{}'::jsonb
       OR COALESCE(verb, '') NOT IN ('delete_task', 'delete_tasks', 'delete_note', 'delete_notes',
          'delete_event', 'delete_events', 'update_task_status', 'update_tasks_status')
       OR jsonb_typeof(p->'ids') IS DISTINCT FROM 'array' THEN RETURN invalid; END IF;
    IF jsonb_array_length(p->'ids') NOT BETWEEN 1 AND 32 OR EXISTS(
      SELECT 1 FROM jsonb_array_elements(p->'ids') e WHERE jsonb_typeof(e) <> 'number'
        OR e::text !~ '^[1-9][0-9]{0,18}$'
    ) THEN RETURN invalid; END IF;
    selected := ARRAY(SELECT jsonb_array_elements_text(p->'ids')::bigint);
    IF cardinality(selected) <> (SELECT count(DISTINCT x) FROM unnest(selected) x)
       OR (verb IN ('delete_task', 'delete_note', 'delete_event', 'update_task_status')
         AND cardinality(selected) <> 1) THEN RETURN invalid; END IF;
    IF verb IN ('update_task_status', 'update_tasks_status') THEN
      IF COALESCE(desired, '') NOT IN ('pending', 'in_progress', 'done') THEN RETURN invalid; END IF;
    ELSIF desired IS NOT NULL THEN RETURN invalid;
    END IF;
  ELSIF op IN ('action_approve', 'action_decline') THEN
    IF p - ARRAY['approval_id', 'key', 'confirmation'] <> '{}'::jsonb
       OR p->>'confirmation' IS DISTINCT FROM
         (CASE WHEN op = 'action_approve' THEN 'APPROVE' ELSE 'DECLINE' END)
       OR jsonb_typeof(p->'approval_id') IS DISTINCT FROM 'string'
       OR jsonb_typeof(p->'key') IS DISTINCT FROM 'string' THEN RETURN invalid; END IF;
    target := (p->>'approval_id')::uuid;
    k := (p->>'key')::uuid;
    decision := CASE WHEN op = 'action_approve' THEN 'approved' ELSE 'declined' END;
    SELECT * INTO a FROM action_approvals WHERE tenant_id = t AND owner_id = u
      AND approval_id = target FOR UPDATE;
    IF NOT FOUND THEN RETURN '{"error":"not_found"}'; END IF;
    IF a.decision_key = k AND a.state = decision THEN RETURN action_summary(a); END IF;
    IF a.state <> 'pending' OR EXISTS(SELECT 1 FROM action_approvals
      WHERE tenant_id = t AND owner_id = u AND decision_key = k) THEN RETURN conflict; END IF;
    IF a.expires_at <= clock_timestamp() THEN RETURN '{"error":"expired"}'; END IF;
    IF decision = 'declined' THEN
      UPDATE action_approvals SET state = decision, decision_key = k, decided_at = clock_timestamp()
        WHERE approval_id = target RETURNING * INTO a;
      RETURN action_summary(a);
    END IF;
    verb := a.operation;
    selected := a.ids;
    desired := a.status;
  ELSE RETURN invalid;
  END IF;

  IF verb IN ('delete_note', 'delete_notes') THEN
    SELECT array_agg(rev ORDER BY id) INTO current_revisions FROM (
      SELECT id, xmin::text || ':' || ctid::text AS rev FROM notes
      WHERE tenant_id = t AND created_by_subject_id = u AND id = ANY(selected) ORDER BY id FOR UPDATE
    ) locked;
  ELSIF verb IN ('delete_event', 'delete_events') THEN
    SELECT array_agg(rev ORDER BY id) INTO current_revisions FROM (
      SELECT id, xmin::text || ':' || ctid::text AS rev FROM events
      WHERE tenant_id = t AND created_by_subject_id = u AND id = ANY(selected) ORDER BY id FOR UPDATE
    ) locked;
  ELSE
    SELECT array_agg(rev ORDER BY id) INTO current_revisions FROM (
      SELECT id, xmin::text || ':' || ctid::text AS rev FROM tasks
      WHERE tenant_id = t AND created_by_subject_id = u AND id = ANY(selected) ORDER BY id FOR UPDATE
    ) locked;
  END IF;

  IF op = 'action_propose' THEN
    IF cardinality(current_revisions) IS DISTINCT FROM cardinality(selected) THEN
      RETURN '{"error":"not_found"}';
    END IF;
    DELETE FROM action_approvals WHERE approval_id IN (
      SELECT approval_id FROM action_approvals WHERE tenant_id = t AND owner_id = u
        AND expires_at < clock_timestamp() - interval '30 days' ORDER BY expires_at LIMIT 50);
    SELECT * INTO a FROM action_approvals WHERE tenant_id = t AND owner_id = u AND state = 'pending'
      AND expires_at > clock_timestamp() AND operation = verb AND ids = selected
      AND status IS NOT DISTINCT FROM desired AND revisions = current_revisions;
    IF FOUND THEN RETURN action_summary(a); END IF;
    IF (SELECT count(*) FROM action_approvals WHERE tenant_id = t AND owner_id = u
        AND state = 'pending' AND expires_at > clock_timestamp()) >= 50 THEN RETURN conflict; END IF;
    INSERT INTO action_approvals(tenant_id, owner_id, operation, ids, status, revisions)
      VALUES(t, u, verb, selected, desired, current_revisions) RETURNING * INTO a;
    RETURN action_summary(a);
  END IF;

  IF a.expires_at <= clock_timestamp() THEN RETURN '{"error":"expired"}'; END IF;
  IF current_revisions IS DISTINCT FROM a.revisions THEN RETURN conflict; END IF;
  IF verb IN ('delete_note', 'delete_notes') THEN
    DELETE FROM notes WHERE tenant_id = t AND created_by_subject_id = u AND id = ANY(selected);
  ELSIF verb IN ('delete_event', 'delete_events') THEN
    DELETE FROM events WHERE tenant_id = t AND created_by_subject_id = u AND id = ANY(selected);
  ELSIF verb IN ('delete_task', 'delete_tasks') THEN
    DELETE FROM tasks WHERE tenant_id = t AND created_by_subject_id = u AND id = ANY(selected);
  ELSE
    UPDATE tasks SET status = desired WHERE tenant_id = t AND created_by_subject_id = u AND id = ANY(selected);
  END IF;
  GET DIAGNOSTICS affected = ROW_COUNT;
  IF affected <> cardinality(selected) THEN RAISE check_violation; END IF;
  UPDATE action_approvals SET state = decision, decision_key = k, decided_at = clock_timestamp()
    WHERE approval_id = target RETURNING * INTO a;
  RETURN action_summary(a);
EXCEPTION WHEN data_exception THEN RETURN invalid;
  WHEN check_violation OR unique_violation THEN RETURN conflict;
END
$$;
REVOKE ALL ON FUNCTION public.action_command(uuid, uuid, text, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.action_command(uuid, uuid, text, jsonb) TO pacetrellis_app;

CREATE OR REPLACE FUNCTION public.workflow_command(t uuid, u uuid, op text, p jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp SET timezone = 'UTC' AS $$
DECLARE
  g task_goals%ROWTYPE;
  r workflow_runs%ROWTYPE;
  old_receipt workflow_receipts%ROWTYPE;
  gid uuid; rid uuid; k uuid; token uuid;
  ready bigint[]; resolved bigint[] := '{}'; previous_count int;
  result jsonb; steps_enriched jsonb; capacities int; failed text;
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
    SELECT * INTO r FROM workflow_runs WHERE run_id = rid;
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
  result := workflow_snapshot(r);
  INSERT INTO workflow_receipts VALUES(rid, k, op, p, result);
  RETURN result;
EXCEPTION WHEN check_violation OR unique_violation OR data_exception OR not_null_violation
  THEN RETURN invalid;
END
$$;
REVOKE ALL ON FUNCTION public.workflow_command(uuid, uuid, text, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.workflow_command(uuid, uuid, text, jsonb) TO pacetrellis_app;
