-- Never infer an instant for a legacy event from a mutable owner preference.
CREATE INDEX unresolved_calendar ON events(tenant_id,created_by_subject_id,id DESC)
  WHERE starts_at IS NULL;

CREATE FUNCTION unresolved_window(t uuid,u uuid,instant timestamptz,until_at timestamptz)
RETURNS boolean LANGUAGE sql STABLE SET search_path=pg_catalog,public,pg_temp AS $$
  SELECT until_at>instant AND EXISTS (SELECT FROM events e WHERE e.tenant_id=t AND e.created_by_subject_id=u
    AND e.starts_at IS NULL AND e.date+e.time<(until_at AT TIME ZONE 'UTC')+interval '24 hours'
    AND e.date+e.time+make_interval(mins=>e.duration_minutes)>
      (instant AT TIME ZONE 'UTC')-interval '24 hours')
$$;
REVOKE ALL ON FUNCTION unresolved_window(uuid,uuid,timestamptz,timestamptz) FROM PUBLIC;

-- Calendar reviews use the next week and the final hour before the deadline.
-- Reject uncertain evidence before it can become a recommendation.
ALTER FUNCTION review_facts(task_goals,timestamptz,text) RENAME TO review_snapshot_facts;
CREATE FUNCTION review_facts(g task_goals, instant timestamptz, specialist text)
RETURNS jsonb LANGUAGE plpgsql STABLE SET search_path=pg_catalog,public,pg_temp AS $$
BEGIN
  IF specialist='calendar' AND (
    unresolved_window(g.tenant_id,g.owner_id,instant,least(instant+interval '7 days',g.deadline))
    OR unresolved_window(g.tenant_id,g.owner_id,g.deadline-interval '1 hour',g.deadline)
  ) THEN RAISE check_violation; END IF;
  RETURN review_snapshot_facts(g,instant,specialist);
END
$$;
REVOKE ALL ON FUNCTION review_facts(task_goals,timestamptz,text) FROM PUBLIC;

-- Invalidate pre-upgrade decisions whose availability used an assumed zone.
UPDATE calendar_revisions r SET revision=revision+1
WHERE EXISTS (SELECT FROM events e WHERE e.tenant_id=r.tenant_id
  AND e.created_by_subject_id=r.owner_id AND e.starts_at IS NULL);

-- A task edited then restored must not revive an older study decision. Use
-- the existing calendar fence after the task lock, as in booking_command.
CREATE FUNCTION invalidate_study_offers() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,public,pg_temp AS $$
BEGIN
  UPDATE calendar_revisions SET revision=revision+1
    WHERE tenant_id=OLD.tenant_id AND owner_id=OLD.created_by_subject_id
      AND EXISTS (SELECT 1 FROM calendar_bookings b WHERE b.tenant_id=OLD.tenant_id
        AND b.owner_id=OLD.created_by_subject_id AND state='pending'
        AND expires_at>clock_timestamp() AND b.study->>'task_id'=OLD.id::text);
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION invalidate_study_offers() FROM PUBLIC;
CREATE TRIGGER study_task_revision AFTER UPDATE OR DELETE ON tasks
  FOR EACH ROW EXECUTE FUNCTION invalidate_study_offers();

ALTER FUNCTION learning_command(uuid,uuid,text,jsonb) RENAME TO learning_snapshot_command;
REVOKE ALL ON FUNCTION learning_snapshot_command(uuid,uuid,text,jsonb)
  FROM PUBLIC,productivity_app;
CREATE FUNCTION learning_command(t uuid,u uuid,op text,p jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp SET timezone='UTC' AS $$
DECLARE
  invalid CONSTANT jsonb := '{"error":"invalid"}';
  result jsonb;
  wall timestamp;
  instant timestamptz;
  until_at timestamptz;
  zone text;
  stored events%ROWTYPE;
BEGIN
  IF COALESCE(runtime_role(t,u),'') NOT IN ('owner','admin','member') THEN
    RETURN '{"error":"forbidden"}';
  END IF;
  IF jsonb_typeof(p) IS DISTINCT FROM 'object' THEN RETURN invalid; END IF;
  IF op='learning_booking_legacy' THEN
    IF p-'before_id'<>'{}' OR (p ? 'before_id' AND
      (jsonb_typeof(p->'before_id')<>'number' OR p->>'before_id' !~ '^[1-9][0-9]{0,18}$'))
      THEN RETURN invalid; END IF;
    WITH page AS (
      SELECT id,left(title,180) AS title,date+time AS wall_time,duration_minutes
        FROM events WHERE tenant_id=t AND created_by_subject_id=u AND starts_at IS NULL
          AND (NOT p ? 'before_id' OR id<(p->>'before_id')::bigint)
        ORDER BY id DESC LIMIT 21
    ), ranked AS (SELECT *,row_number() OVER (ORDER BY id DESC) AS pos FROM page)
    SELECT jsonb_build_object(
      'events',COALESCE(jsonb_agg(jsonb_build_object('event_id',id,'title',title,
        'wall_time',wall_time,'duration_minutes',duration_minutes) ORDER BY id DESC)
        FILTER (WHERE pos<=20),'[]'::jsonb),
      'next_before_id',CASE WHEN count(*)>20 THEN min(id) FILTER (WHERE pos<=20) END)
      INTO result FROM ranked;
    RETURN result;
  ELSIF op='learning_booking_resolve' THEN
    zone:=p->>'timezone';
    IF p-ARRAY['event_id','timezone','start','confirmation']<>'{}'
      OR p->>'confirmation' IS DISTINCT FROM 'CONFIRM_TIMEZONE'
      OR jsonb_typeof(p->'event_id') IS DISTINCT FROM 'number'
      OR p->>'event_id' !~ '^[1-9][0-9]{0,18}$'
      OR jsonb_typeof(p->'start') IS DISTINCT FROM 'string'
      OR p->>'start' !~ ('^[0-9]{4}-[0-9]{2}-[0-9]{2}T([01][0-9]|2[0-3]):[0-5][0-9]' ||
        ':[0-5][0-9]([.][0-9]{1,6})?(Z|[+-][0-9]{2}:[0-5][0-9])$')
      OR zone IS NULL OR length(zone)>64 OR zone !~ '^(UTC|[A-Za-z_]+/[A-Za-z_0-9+/-]+)$'
      OR NOT EXISTS(SELECT FROM pg_timezone_names WHERE name=zone) THEN RETURN invalid; END IF;
    instant:=(p->>'start')::timestamptz;
    wall:=(p->>'start')::timestamp;
    SELECT * INTO stored FROM events WHERE tenant_id=t AND created_by_subject_id=u
      AND id=(p->>'event_id')::bigint FOR UPDATE;
    IF NOT FOUND THEN RETURN '{"error":"not_found"}'; END IF;
    -- The explicit offset selects a fold. No offset can round-trip a gap.
    IF stored.date+stored.time<>wall OR instant AT TIME ZONE zone<>wall
      OR (stored.starts_at IS NOT NULL AND
        (stored.starts_at<>instant OR stored.event_timezone<>zone)) THEN
      RETURN '{"error":"conflict"}';
    END IF;
    IF stored.starts_at IS NULL THEN
      UPDATE events SET starts_at=instant,event_timezone=zone WHERE id=stored.id;
    END IF;
    RETURN jsonb_build_object('event_id',stored.id,'resolved',true);
  END IF;

  result:=learning_snapshot_command(t,u,op,p);
  IF result ? 'error' THEN RETURN result; END IF;
  IF op='learning_inputs' THEN
    instant:=(result->>'now')::timestamptz;
    until_at:=least(instant+interval '31 days',(result->>'deadline')::timestamptz);
  ELSIF op='learning_booking_propose' THEN
    -- booking_command has acquired the calendar lock. A later concurrent
    -- calendar change will invalidate the proposal at approval time.
    instant:=(result->>'start')::timestamptz;
    until_at:=instant+make_interval(mins=>(result->>'duration_minutes')::integer);
  ELSE RETURN result;
  END IF;
  -- Bound all possible source offsets conservatively. Preserve the old SQL
  -- snapshot for diagnostics, flag it as unsafe for issuing a new plan.
  IF unresolved_window(t,u,instant,until_at) THEN
    IF op='learning_inputs' THEN RETURN result || '{"unresolved_calendar":true}'::jsonb; END IF;
    RAISE SQLSTATE 'P3401';
  END IF;
  RETURN result;
EXCEPTION
  WHEN SQLSTATE 'P3401' THEN RETURN '{"error":"conflict"}';
  WHEN data_exception THEN RETURN invalid;
END
$$;
REVOKE ALL ON FUNCTION learning_command(uuid,uuid,text,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION learning_command(uuid,uuid,text,jsonb) TO productivity_app;
