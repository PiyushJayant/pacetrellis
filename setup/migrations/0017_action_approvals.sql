-- Human decisions bind one exact proposal, including the current versions of
-- every owned target. Only the application receives the private command grant.
CREATE TABLE action_approvals (
  approval_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL, owner_id uuid NOT NULL,
  FOREIGN KEY (tenant_id,owner_id) REFERENCES tenant_memberships ON DELETE CASCADE,
  operation text NOT NULL CHECK (operation IN (
    'delete_task','delete_tasks','delete_note','delete_notes','delete_event','delete_events',
    'update_task_status','update_tasks_status')),
  ids bigint[] NOT NULL CHECK (cardinality(ids) BETWEEN 1 AND 32),
  status text CHECK (status IN ('pending','in_progress','done')),
  revisions text[] NOT NULL CHECK (cardinality(revisions)=cardinality(ids)),
  state text NOT NULL DEFAULT 'pending' CHECK (state IN ('pending','approved','declined')),
  expires_at timestamptz NOT NULL DEFAULT clock_timestamp()+interval '5 minutes',
  decision_key uuid, decided_at timestamptz,
  UNIQUE(tenant_id,owner_id,decision_key),
  CHECK ((status IS NOT NULL)=(operation IN ('update_task_status','update_tasks_status'))),
  CHECK ((state='pending')=(decision_key IS NULL)),
  CHECK ((state='pending')=(decided_at IS NULL))
);
CREATE INDEX action_approval_expiry ON action_approvals(tenant_id,owner_id,expires_at);
REVOKE ALL ON action_approvals FROM PUBLIC,productivity_app;

-- Once authority is lost, reactivation cannot revive a pending decision.
CREATE FUNCTION action_deauthorize() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,public,pg_temp AS $$
BEGIN
  IF TG_TABLE_NAME='tenant_memberships' THEN
    DELETE FROM action_approvals WHERE tenant_id=NEW.tenant_id AND owner_id=NEW.subject_id;
  ELSIF TG_TABLE_NAME='tenants' THEN
    DELETE FROM action_approvals WHERE tenant_id=NEW.id;
  ELSE
    DELETE FROM action_approvals WHERE owner_id=NEW.id;
  END IF;
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION action_deauthorize() FROM PUBLIC;
CREATE TRIGGER action_membership_loss AFTER UPDATE OF role,status ON tenant_memberships
  FOR EACH ROW WHEN (NEW.status<>'active' OR NEW.role='viewer') EXECUTE FUNCTION action_deauthorize();
CREATE TRIGGER action_tenant_loss AFTER UPDATE OF status ON tenants
  FOR EACH ROW WHEN (NEW.status<>'active') EXECUTE FUNCTION action_deauthorize();
CREATE TRIGGER action_subject_loss AFTER UPDATE OF disabled_at ON subjects
  FOR EACH ROW WHEN (NEW.disabled_at IS NOT NULL) EXECUTE FUNCTION action_deauthorize();

CREATE FUNCTION action_summary(a action_approvals) RETURNS jsonb LANGUAGE sql STABLE
SET search_path=pg_catalog,public,pg_temp AS $$
  SELECT jsonb_build_object('approval_id',a.approval_id,'operation',a.operation,'ids',a.ids,
    'status',a.status,'state',a.state,'expires_at',a.expires_at)
$$;
REVOKE ALL ON FUNCTION action_summary(action_approvals) FROM PUBLIC;

CREATE FUNCTION action_command(t uuid,u uuid,op text,p jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE
  a action_approvals%ROWTYPE;
  verb text; selected bigint[]; desired text; current_revisions text[];
  target uuid; k uuid; decision text; affected int;
  invalid CONSTANT jsonb := '{"error":"invalid"}';
  conflict CONSTANT jsonb := '{"error":"conflict"}';
BEGIN
  IF COALESCE(runtime_role(t,u),'') NOT IN ('member','admin','owner') THEN
    RETURN '{"error":"forbidden"}';
  END IF;
  IF jsonb_typeof(p) IS DISTINCT FROM 'object' THEN RETURN invalid; END IF;
  IF op='action_list' THEN
    IF p<>'{}' THEN RETURN invalid; END IF;
    RETURN jsonb_build_object('approvals',COALESCE((
      SELECT jsonb_agg(action_summary(s) ORDER BY s.expires_at,s.approval_id)
      FROM action_approvals s WHERE tenant_id=t AND owner_id=u AND state='pending'
        AND expires_at>clock_timestamp()
    ),'[]'::jsonb));
  END IF;
  -- Serialize decisions, idempotency keys and the outstanding proposal cap per owner.
  PERFORM pg_advisory_xact_lock(hashtextextended(t::text || u::text,17));
  IF op='action_propose' THEN
    verb := p->>'operation';
    desired := p->>'status';
    IF p-ARRAY['operation','ids','status']<>'{}'
       OR COALESCE(verb,'') NOT IN ('delete_task','delete_tasks','delete_note','delete_notes',
          'delete_event','delete_events','update_task_status','update_tasks_status')
       OR jsonb_typeof(p->'ids') IS DISTINCT FROM 'array' THEN RETURN invalid; END IF;
    IF jsonb_array_length(p->'ids') NOT BETWEEN 1 AND 32 OR EXISTS(
      SELECT 1 FROM jsonb_array_elements(p->'ids') e WHERE jsonb_typeof(e)<>'number'
        OR e::text !~ '^[1-9][0-9]{0,18}$'
    ) THEN RETURN invalid; END IF;
    selected := ARRAY(SELECT jsonb_array_elements_text(p->'ids')::bigint);
    IF cardinality(selected)<>(SELECT count(DISTINCT x) FROM unnest(selected) x)
       OR (verb IN ('delete_task','delete_note','delete_event','update_task_status')
         AND cardinality(selected)<>1) THEN RETURN invalid; END IF;
    IF verb IN ('update_task_status','update_tasks_status') THEN
      IF COALESCE(desired,'') NOT IN ('pending','in_progress','done') THEN RETURN invalid; END IF;
    ELSIF desired IS NOT NULL THEN RETURN invalid;
    END IF;
  ELSIF op IN ('action_approve','action_decline') THEN
    IF p-ARRAY['approval_id','key','confirmation']<>'{}'
       OR p->>'confirmation' IS DISTINCT FROM
         (CASE WHEN op='action_approve' THEN 'APPROVE' ELSE 'DECLINE' END)
       OR jsonb_typeof(p->'approval_id') IS DISTINCT FROM 'string'
       OR jsonb_typeof(p->'key') IS DISTINCT FROM 'string' THEN RETURN invalid; END IF;
    target := (p->>'approval_id')::uuid;
    k := (p->>'key')::uuid;
    decision := CASE WHEN op='action_approve' THEN 'approved' ELSE 'declined' END;
    SELECT * INTO a FROM action_approvals WHERE tenant_id=t AND owner_id=u
      AND approval_id=target FOR UPDATE;
    IF NOT FOUND THEN RETURN '{"error":"not_found"}'; END IF;
    IF a.decision_key=k AND a.state=decision THEN RETURN action_summary(a); END IF;
    IF a.state<>'pending' OR EXISTS(SELECT 1 FROM action_approvals
      WHERE tenant_id=t AND owner_id=u AND decision_key=k) THEN RETURN conflict; END IF;
    IF a.expires_at<=clock_timestamp() THEN RETURN '{"error":"expired"}'; END IF;
    IF decision='declined' THEN
      UPDATE action_approvals SET state=decision,decision_key=k,decided_at=clock_timestamp()
        WHERE approval_id=target RETURNING * INTO a;
      RETURN action_summary(a);
    END IF;
    verb := a.operation;
    selected := a.ids;
    desired := a.status;
  ELSE RETURN invalid;
  END IF;

  -- These short-lived physical versions are never returned to the caller.
  -- xmin detects replacement, ctid also detects edits in the same transaction.
  -- A table rewrite can safely invalidate a proposal. Lock in deterministic order.
  IF verb IN ('delete_note','delete_notes') THEN
    SELECT array_agg(rev ORDER BY id) INTO current_revisions FROM (
      SELECT id,xmin::text||':'||ctid::text AS rev FROM notes
      WHERE tenant_id=t AND created_by_subject_id=u AND id=ANY(selected) ORDER BY id FOR UPDATE
    ) locked;
  ELSIF verb IN ('delete_event','delete_events') THEN
    SELECT array_agg(rev ORDER BY id) INTO current_revisions FROM (
      SELECT id,xmin::text||':'||ctid::text AS rev FROM events
      WHERE tenant_id=t AND created_by_subject_id=u AND id=ANY(selected) ORDER BY id FOR UPDATE
    ) locked;
  ELSE
    SELECT array_agg(rev ORDER BY id) INTO current_revisions FROM (
      SELECT id,xmin::text||':'||ctid::text AS rev FROM tasks
      WHERE tenant_id=t AND created_by_subject_id=u AND id=ANY(selected) ORDER BY id FOR UPDATE
    ) locked;
  END IF;

  IF op='action_propose' THEN
    IF cardinality(current_revisions) IS DISTINCT FROM cardinality(selected) THEN
      RETURN '{"error":"not_found"}';
    END IF;
    DELETE FROM action_approvals WHERE approval_id IN (
      SELECT approval_id FROM action_approvals WHERE tenant_id=t AND owner_id=u
        AND expires_at<clock_timestamp()-interval '30 days' ORDER BY expires_at LIMIT 50);
    SELECT * INTO a FROM action_approvals WHERE tenant_id=t AND owner_id=u AND state='pending'
      AND expires_at>clock_timestamp() AND operation=verb AND ids=selected
      AND status IS NOT DISTINCT FROM desired AND revisions=current_revisions;
    IF FOUND THEN RETURN action_summary(a); END IF;
    IF (SELECT count(*) FROM action_approvals WHERE tenant_id=t AND owner_id=u
        AND state='pending' AND expires_at>clock_timestamp())>=50 THEN RETURN conflict; END IF;
    INSERT INTO action_approvals(tenant_id,owner_id,operation,ids,status,revisions)
      VALUES(t,u,verb,selected,desired,current_revisions) RETURNING * INTO a;
    RETURN action_summary(a);
  END IF;

  -- Recheck the clock after waiting on any concurrent writes.
  IF a.expires_at<=clock_timestamp() THEN RETURN '{"error":"expired"}'; END IF;
  IF current_revisions IS DISTINCT FROM a.revisions THEN RETURN conflict; END IF;
  IF verb IN ('delete_note','delete_notes') THEN
    DELETE FROM notes WHERE tenant_id=t AND created_by_subject_id=u AND id=ANY(selected);
  ELSIF verb IN ('delete_event','delete_events') THEN
    DELETE FROM events WHERE tenant_id=t AND created_by_subject_id=u AND id=ANY(selected);
  ELSIF verb IN ('delete_task','delete_tasks') THEN
    DELETE FROM tasks WHERE tenant_id=t AND created_by_subject_id=u AND id=ANY(selected);
  ELSE
    UPDATE tasks SET status=desired WHERE tenant_id=t AND created_by_subject_id=u AND id=ANY(selected);
  END IF;
  GET DIAGNOSTICS affected = ROW_COUNT;
  IF affected<>cardinality(selected) THEN RAISE check_violation; END IF;
  UPDATE action_approvals SET state=decision,decision_key=k,decided_at=clock_timestamp()
    WHERE approval_id=target RETURNING * INTO a;
  RETURN action_summary(a);
EXCEPTION WHEN data_exception THEN RETURN invalid;
  WHEN check_violation OR unique_violation THEN RETURN conflict;
END
$$;
REVOKE ALL ON FUNCTION action_command(uuid,uuid,text,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION action_command(uuid,uuid,text,jsonb) TO productivity_app;
