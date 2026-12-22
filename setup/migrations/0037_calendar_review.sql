-- Preserve identical retries of the selected offset. Edits to source
-- facts invalidate the displayed version, including an edit followed by undo.
ALTER TABLE public.events ADD COLUMN review_version bigint NOT NULL DEFAULT 1;
CREATE FUNCTION public.track_event_review_version() RETURNS trigger LANGUAGE plpgsql
SET search_path=pg_catalog,public,pg_temp AS $$
BEGIN
  NEW.review_version := OLD.review_version;
  IF (NEW.tenant_id,NEW.created_by_subject_id,NEW.title,NEW.description,
      NEW.date,NEW.time,NEW.duration_minutes) IS DISTINCT FROM
     (OLD.tenant_id,OLD.created_by_subject_id,OLD.title,OLD.description,
      OLD.date,OLD.time,OLD.duration_minutes)
     OR (OLD.starts_at IS NOT NULL AND (NEW.starts_at,NEW.event_timezone)
         IS DISTINCT FROM (OLD.starts_at,OLD.event_timezone)) THEN
    NEW.review_version := OLD.review_version + 1;
  END IF;
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION public.track_event_review_version() FROM PUBLIC;
CREATE TRIGGER track_event_review BEFORE UPDATE ON public.events
  FOR EACH ROW EXECUTE FUNCTION public.track_event_review_version();

CREATE OR REPLACE FUNCTION public.learning_command(t uuid,u uuid,op text,p jsonb) RETURNS jsonb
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
      SELECT id,left(title,180) AS title,date+time AS wall_time,duration_minutes,review_version
        FROM events WHERE tenant_id=t AND created_by_subject_id=u AND starts_at IS NULL
          AND (NOT p ? 'before_id' OR id<(p->>'before_id')::bigint)
        ORDER BY id DESC LIMIT 21
    ), ranked AS (SELECT *,row_number() OVER (ORDER BY id DESC) AS pos FROM page)
    SELECT jsonb_build_object(
      'events',COALESCE(jsonb_agg(jsonb_build_object('event_id',id,'title',title,
        'version',review_version,'wall_time',wall_time,'duration_minutes',duration_minutes) ORDER BY id DESC)
        FILTER (WHERE pos<=20),'[]'::jsonb),
      'next_before_id',CASE WHEN count(*)>20 THEN min(id) FILTER (WHERE pos<=20) END)
      INTO result FROM ranked;
    RETURN result;
  ELSIF op='learning_booking_resolve' THEN
    zone:=p->>'timezone';
    IF p-ARRAY['event_id','timezone','start','confirmation','version']<>'{}'
      OR jsonb_typeof(p->'version') IS DISTINCT FROM 'number'
      OR p->>'version' !~ '^[1-9][0-9]{0,15}$'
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
    IF stored.review_version<>(p->>'version')::bigint
      OR stored.date+stored.time<>wall OR instant AT TIME ZONE zone<>wall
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
