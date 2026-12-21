-- The workflow command already holds the parent, run and owned task locks.
-- Use the unique finish receipt so a retried response cannot publish twice.
-- This trigger also runs on scheduled batches. The dispatch checkpoint will
-- see the same facts and will only update its scheduling metadata.
CREATE FUNCTION refresh_workflow_progress() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
  g task_goals%ROWTYPE;
  done bigint[];
  missing boolean;
  issue text;
  notice text;
BEGIN
  SELECT a.* INTO g FROM workflow_runs r JOIN task_goals a USING (goal_id)
    WHERE r.run_id = NEW.run_id AND r.state = 'active' AND a.state = 'active'
    FOR UPDATE OF a;
  IF NOT FOUND THEN RETURN NEW; END IF;

  SELECT COALESCE(array_agg(p.id ORDER BY p.pos) FILTER (WHERE t.status = 'done'), '{}'),
         bool_or(t.id IS NULL)
    INTO done, missing
    FROM unnest(g.task_ids) WITH ORDINALITY p(id, pos)
    LEFT JOIN tasks t ON t.id = p.id AND t.tenant_id = g.tenant_id
      AND t.created_by_subject_id = g.owner_id;
  issue := CASE WHEN missing THEN 'missing_task'
                WHEN done <> g.task_ids AND g.deadline <= clock_timestamp() THEN 'overdue' END;
  IF issue IS NOT DISTINCT FROM g.blocker AND done = g.done_ids THEN
    RETURN NEW;
  END IF;
  notice := CASE WHEN issue IS NOT NULL AND issue IS DISTINCT FROM g.blocker
                 THEN 'blocked' ELSE 'progress' END;

  -- Only the final dependency join can complete a goal. The workflow claim
  -- already charged this batch. Preserve its budget, leases and next check.
  UPDATE task_goals SET done_ids = done, blocker = issue,
    version = version + 1, updated_at = clock_timestamp(),
    approval_id = NULL, approval_task = NULL, approval_task_updated = NULL, approval_expires = NULL
    WHERE goal_id = g.goal_id RETURNING * INTO g;
  INSERT INTO task_goal_notifications(goal_id, version, kind, done_count)
    VALUES (g.goal_id, g.version, notice, cardinality(done));
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION refresh_workflow_progress() FROM PUBLIC;
CREATE TRIGGER workflow_progress AFTER INSERT ON workflow_receipts
  FOR EACH ROW WHEN (NEW.operation = 'workflow_finish')
  EXECUTE FUNCTION refresh_workflow_progress();
