-- Keep the original inbox shape for serving clients that reject unknown fields.
-- Only callers requesting target summaries pay for the owner-scoped lookups.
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
    IF p NOT IN ('{}'::jsonb, '{"include_targets":true}'::jsonb) THEN RETURN invalid; END IF;
    RETURN jsonb_build_object('approvals', COALESCE((
      SELECT jsonb_agg(
        action_summary(s) || CASE WHEN p = '{}'::jsonb THEN '{}'::jsonb
        ELSE jsonb_build_object('targets', COALESCE((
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
        ), '[]'::jsonb)) END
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
