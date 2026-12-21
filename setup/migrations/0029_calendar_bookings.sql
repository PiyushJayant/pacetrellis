-- A booked event keeps its actual instant even if the owner's preferences
-- change. Existing events and demo creates retain the legacy wall clock.
ALTER TABLE events ADD COLUMN starts_at timestamptz, ADD COLUMN event_timezone text,
  ADD CONSTRAINT booked_event_time CHECK (
    (starts_at IS NULL AND event_timezone IS NULL) OR
    (starts_at IS NOT NULL AND event_timezone IS NOT NULL AND isfinite(starts_at)
     AND date+time = starts_at AT TIME ZONE event_timezone)
  );

-- One durable serialization point per calendar. A version survives event
-- deletion, so an insert followed by a delete cannot revive stale consent.
CREATE TABLE calendar_revisions (
  tenant_id uuid NOT NULL, owner_id uuid NOT NULL, revision bigint NOT NULL DEFAULT 0,
  PRIMARY KEY (tenant_id,owner_id),
  FOREIGN KEY (tenant_id,owner_id) REFERENCES tenant_memberships ON DELETE CASCADE
);
CREATE TABLE calendar_bookings (
  booking_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL, owner_id uuid NOT NULL,
  FOREIGN KEY (tenant_id,owner_id) REFERENCES tenant_memberships ON DELETE CASCADE,
  title text NOT NULL CHECK (length(title) BETWEEN 1 AND 180 AND title ~ '[^[:space:]]'),
  description text NOT NULL CHECK (length(description)<=1000),
  starts_at timestamptz NOT NULL CHECK (isfinite(starts_at)), zone_name text NOT NULL,
  duration_minutes integer NOT NULL CHECK (duration_minutes BETWEEN 1 AND 1440),
  study jsonb, study_deadline timestamptz, preferences jsonb NOT NULL,
  calendar_revision bigint NOT NULL,
  expires_at timestamptz NOT NULL DEFAULT clock_timestamp()+interval '5 minutes',
  state text NOT NULL DEFAULT 'pending' CHECK (state IN ('pending','approved','declined')),
  decision_key uuid, event_id bigint,
  UNIQUE (tenant_id,owner_id,decision_key),
  CHECK ((study IS NULL)=(study_deadline IS NULL)),
  CHECK ((state='pending')=(decision_key IS NULL)),
  -- Keep the original receipt even when the event is deleted later.
  CHECK ((state='approved')=(event_id IS NOT NULL))
);
CREATE INDEX calendar_booking_expiry ON calendar_bookings(tenant_id,owner_id,expires_at);
REVOKE ALL ON calendar_revisions,calendar_bookings FROM PUBLIC,productivity_app,productivity_dispatch;

CREATE FUNCTION calendar_changed() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,public,pg_temp AS $$
BEGIN
  IF TG_OP='UPDATE' AND OLD.starts_at IS NOT NULL AND
     (NEW.starts_at,NEW.event_timezone,NEW.date,NEW.time,NEW.duration_minutes)
       IS DISTINCT FROM (OLD.starts_at,OLD.event_timezone,OLD.date,OLD.time,OLD.duration_minutes)
    THEN RAISE check_violation; END IF;
  IF TG_OP IN ('UPDATE','DELETE') THEN
    INSERT INTO calendar_revisions VALUES(OLD.tenant_id,OLD.created_by_subject_id,1)
      ON CONFLICT (tenant_id,owner_id) DO UPDATE SET revision=calendar_revisions.revision+1;
  END IF;
  IF TG_OP='INSERT' OR (TG_OP='UPDATE' AND (OLD.tenant_id,OLD.created_by_subject_id)
        IS DISTINCT FROM (NEW.tenant_id,NEW.created_by_subject_id)) THEN
    INSERT INTO calendar_revisions VALUES(NEW.tenant_id,NEW.created_by_subject_id,1)
      ON CONFLICT (tenant_id,owner_id) DO UPDATE SET revision=calendar_revisions.revision+1;
  END IF;
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION calendar_changed() FROM PUBLIC;
CREATE TRIGGER calendar_revision_change AFTER INSERT OR UPDATE OR DELETE ON events
  FOR EACH ROW EXECUTE FUNCTION calendar_changed();

CREATE FUNCTION booking_deauthorize() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,public,pg_temp AS $$
BEGIN
  IF TG_TABLE_NAME='tenant_memberships' THEN
    DELETE FROM calendar_bookings WHERE tenant_id=NEW.tenant_id AND owner_id=NEW.subject_id
      AND state='pending';
  ELSIF TG_TABLE_NAME='tenants' THEN
    DELETE FROM calendar_bookings WHERE tenant_id=NEW.id AND state='pending';
  ELSE
    DELETE FROM calendar_bookings WHERE owner_id=NEW.id AND state='pending';
  END IF;
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION booking_deauthorize() FROM PUBLIC;
CREATE TRIGGER booking_membership_loss AFTER UPDATE OF role,status ON tenant_memberships
  FOR EACH ROW WHEN (NEW.status<>'active' OR NEW.role='viewer') EXECUTE FUNCTION booking_deauthorize();
CREATE TRIGGER booking_tenant_loss AFTER UPDATE OF status ON tenants
  FOR EACH ROW WHEN (NEW.status<>'active') EXECUTE FUNCTION booking_deauthorize();
CREATE TRIGGER booking_subject_loss AFTER UPDATE OF disabled_at ON subjects
  FOR EACH ROW WHEN (NEW.disabled_at IS NOT NULL) EXECUTE FUNCTION booking_deauthorize();

CREATE FUNCTION booking_summary(b calendar_bookings) RETURNS jsonb LANGUAGE sql STABLE
SET search_path=pg_catalog,public,pg_temp AS $$
  SELECT jsonb_build_object(
    'booking_id',b.booking_id,'title',b.title,'description',b.description,
    'start',b.starts_at,'timezone',b.zone_name,'duration_minutes',b.duration_minutes,
    'study',b.study,'expires_at',b.expires_at,'state',b.state,'event_id',b.event_id)
$$;
REVOKE ALL ON FUNCTION booking_summary(calendar_bookings) FROM PUBLIC;

-- Called only after learning_command has locked current writer authority.
CREATE FUNCTION booking_command(t uuid,u uuid,op text,p jsonb) RETURNS jsonb
LANGUAGE plpgsql SET search_path=pg_catalog,public,pg_temp SET timezone='UTC' AS $$
DECLARE
  b calendar_bookings%ROWTYPE; g task_goals%ROWTYPE;
  proposed boolean := op='learning_booking_propose';
  k uuid; decision text; rev bigint; prefs jsonb; existing jsonb; zone text; hours text; displayed text;
  ends_at timestamptz; wall timestamp; wall_end timestamp; selected bigint; booked bigint;
  invalid CONSTANT jsonb := '{"error":"invalid"}';
  conflict CONSTANT jsonb := '{"error":"conflict"}';
  absent CONSTANT jsonb := '{"error":"not_found"}';
  expired CONSTANT jsonb := '{"error":"expired"}';
BEGIN
  IF op IS NULL OR jsonb_typeof(p) IS DISTINCT FROM 'object' THEN RETURN invalid; END IF;
  IF op='learning_booking_list' THEN
    IF p<>'{}' THEN RETURN invalid; END IF;
    RETURN jsonb_build_object('bookings',COALESCE((
      SELECT jsonb_agg(booking_summary(a) ORDER BY a.expires_at,a.booking_id)
        FROM calendar_bookings a WHERE tenant_id=t AND owner_id=u AND state='pending'
          AND expires_at>clock_timestamp()
    ),'[]'::jsonb));
  END IF;

  -- Serialize the proposal cap and decisions, including reuse of a key for
  -- another booking. Only confirmed decisions contain server-bound tokens.
  PERFORM pg_advisory_xact_lock(hashtextextended(t::text||u::text,29));
  IF proposed THEN
    IF p-ARRAY['title','description','start','timezone','duration_minutes','study']<>'{}'
       OR jsonb_typeof(p->'title') IS DISTINCT FROM 'string'
       OR (p->>'title') !~ '[^[:space:]]' OR length(p->>'title')>180
       OR jsonb_typeof(p->'description') IS DISTINCT FROM 'string'
       OR length(p->>'description')>1000
       OR jsonb_typeof(p->'duration_minutes') IS DISTINCT FROM 'number'
       OR p->>'duration_minutes' !~ '^[1-9][0-9]{0,3}$'
       OR (p->>'duration_minutes')::integer>1440
       OR jsonb_typeof(p->'start') IS DISTINCT FROM 'string'
       OR p->>'start' !~ ('^[0-9]{4}-[0-9]{2}-[0-9]{2}T([01][0-9]|2[0-3]):[0-5][0-9]' ||
          '(:[0-5][0-9]([.][0-9]{1,6})?)?(Z|[+-][0-9]{2}:[0-5][0-9])$')
       OR jsonb_typeof(p->'timezone') IS DISTINCT FROM 'string'
       OR length(p->>'timezone')>64 OR p->>'timezone' !~ '^(UTC|[A-Za-z_]+/[A-Za-z_0-9+/-]+)$'
       OR NOT EXISTS(SELECT 1 FROM pg_timezone_names WHERE name=p->>'timezone')
      THEN RETURN invalid; END IF;
    b.title:=p->>'title'; b.description:=p->>'description';
    b.starts_at:=(p->>'start')::timestamptz; b.zone_name:=p->>'timezone';
    b.duration_minutes:=(p->>'duration_minutes')::integer; b.study:=p->'study';
    IF b.study IS NOT NULL AND (
      jsonb_typeof(b.study)<>'object' OR b.study-ARRAY['goal_id','task_id','version']<>'{}'
      OR jsonb_typeof(b.study->'goal_id') IS DISTINCT FROM 'string'
      OR jsonb_typeof(b.study->'task_id') IS DISTINCT FROM 'number'
      OR b.study->>'task_id' !~ '^[1-9][0-9]{0,18}$'
      OR jsonb_typeof(b.study->'version') IS DISTINCT FROM 'number'
      OR b.study->>'version' !~ '^[1-9][0-9]{0,18}$'
    ) THEN RETURN invalid; END IF;
  ELSIF op IN ('learning_booking_approve','learning_booking_decline') THEN
    IF jsonb_typeof(p->'booking_id') IS DISTINCT FROM 'string'
      OR jsonb_typeof(p->'key') IS DISTINCT FROM 'string' THEN RETURN invalid; END IF;
    IF op='learning_booking_approve' THEN
      IF p-ARRAY['booking_id','key','confirmation','tenant_token','subject_token']<>'{}'
        OR p->>'confirmation' IS DISTINCT FROM 'BOOK_EVENT'
        OR jsonb_typeof(p->'tenant_token') IS DISTINCT FROM 'string'
        OR jsonb_typeof(p->'subject_token') IS DISTINCT FROM 'string'
        OR p->>'tenant_token' !~ '^[a-f0-9]{64}$' OR p->>'subject_token' !~ '^[a-f0-9]{64}$'
        THEN RETURN invalid; END IF;
      decision:='approved';
    ELSE
      IF p-ARRAY['booking_id','key','confirmation']<>'{}'
        OR p->>'confirmation' IS DISTINCT FROM 'DECLINE' THEN RETURN invalid; END IF;
      decision:='declined';
    END IF;
    k:=(p->>'key')::uuid;
    SELECT * INTO b FROM calendar_bookings WHERE tenant_id=t AND owner_id=u
      AND booking_id=(p->>'booking_id')::uuid FOR UPDATE;
    IF NOT FOUND THEN RETURN absent; END IF;
    IF b.state=decision AND b.decision_key=k THEN RETURN booking_summary(b); END IF;
    IF b.state<>'pending' OR EXISTS(SELECT 1 FROM calendar_bookings
      WHERE tenant_id=t AND owner_id=u AND decision_key=k) THEN RETURN conflict; END IF;
    IF b.expires_at<=clock_timestamp() THEN RETURN expired; END IF;
    IF decision='declined' THEN
      UPDATE calendar_bookings SET state=decision,decision_key=k WHERE booking_id=b.booking_id
        RETURNING * INTO b;
      RETURN booking_summary(b);
    END IF;
  ELSE RETURN invalid;
  END IF;

  IF b.study IS NOT NULL THEN
    SELECT * INTO g FROM task_goals WHERE tenant_id=t AND owner_id=u
      AND goal_id=(b.study->>'goal_id')::uuid FOR SHARE;
    IF NOT FOUND THEN RETURN absent; END IF;
    selected:=(b.study->>'task_id')::bigint;
    IF g.state<>'active' OR g.version<>(b.study->>'version')::bigint
       OR NOT selected=ANY(g.task_ids) OR (NOT proposed AND b.study_deadline<>g.deadline)
      THEN RETURN conflict; END IF;
    SELECT COALESCE(NULLIF(left(btrim(title),180),''),'Untitled task') INTO displayed
      FROM tasks WHERE tenant_id=t AND created_by_subject_id=u AND id=selected AND status<>'done'
      FOR SHARE;
    IF displayed IS DISTINCT FROM b.title THEN RETURN conflict; END IF;
  END IF;

  -- Use the memory writer's locks even when no preference exists yet.
  PERFORM pg_advisory_xact_lock(hashtextextended(t::text||u::text||'timezone',13));
  IF b.study IS NOT NULL THEN
    PERFORM pg_advisory_xact_lock(hashtextextended(t::text||u::text||'work_hours',13));
  END IF;
  -- Raw event inserts, updates and deletes take this same row lock. Recheck
  -- current availability only after waiting for those transactions.
  IF proposed THEN
    INSERT INTO calendar_revisions(tenant_id,owner_id) VALUES(t,u) ON CONFLICT DO NOTHING;
  END IF;
  SELECT revision INTO rev FROM calendar_revisions WHERE tenant_id=t AND owner_id=u FOR UPDATE;
  IF NOT FOUND OR (NOT proposed AND b.calendar_revision<>rev) THEN RETURN conflict; END IF;
  SELECT COALESCE(jsonb_object_agg(topic,jsonb_build_object('value',value,'version',version)),'{}')
    INTO prefs FROM scoped_memories WHERE tenant_id=t AND owner_id=u AND source='user_confirmed'
      AND kind IN ('fact','preference') AND expires_at>clock_timestamp()
      AND (topic='timezone' OR (topic='work_hours' AND b.study IS NOT NULL));
  IF NOT proposed AND b.preferences<>prefs THEN RETURN conflict; END IF;
  zone:=COALESCE(prefs#>>'{timezone,value}','UTC');
  hours:=COALESCE(prefs#>>'{work_hours,value}','09:00-18:00');
  ends_at:=b.starts_at+make_interval(mins=>b.duration_minutes);
  wall:=b.starts_at AT TIME ZONE b.zone_name;
  wall_end:=ends_at AT TIME ZONE b.zone_name;
  IF b.study IS NOT NULL AND (
    b.zone_name<>zone OR ends_at>g.deadline OR wall::date<>wall_end::date
    OR wall::time<left(hours,5)::time OR wall_end::time>right(hours,5)::time
    OR wall_end-wall<>ends_at-b.starts_at
  ) THEN RETURN conflict; END IF;
  -- Half-open intervals allow adjacent events. Resolve legacy local times
  -- using the same preferences as the planner and reviewer.
  IF EXISTS (
    SELECT 1 FROM events e WHERE e.tenant_id=t AND e.created_by_subject_id=u
      AND COALESCE(e.starts_at,(e.date+e.time) AT TIME ZONE zone)<ends_at
      AND COALESCE(e.starts_at,(e.date+e.time) AT TIME ZONE zone)
            +make_interval(mins=>e.duration_minutes)>b.starts_at
  ) THEN RETURN conflict; END IF;
  IF b.starts_at<=clock_timestamp() THEN RETURN conflict; END IF;

  IF proposed THEN
    DELETE FROM calendar_bookings WHERE booking_id IN (
      SELECT booking_id FROM calendar_bookings WHERE tenant_id=t AND owner_id=u
        AND expires_at<clock_timestamp()-interval '30 days' ORDER BY expires_at LIMIT 50);
    SELECT booking_summary(a) INTO existing FROM calendar_bookings a
      WHERE tenant_id=t AND owner_id=u AND state='pending' AND expires_at>clock_timestamp()
        AND title=b.title AND description=b.description AND starts_at=b.starts_at
        AND zone_name=b.zone_name AND duration_minutes=b.duration_minutes
        AND study IS NOT DISTINCT FROM b.study AND study_deadline IS NOT DISTINCT FROM g.deadline
        AND calendar_revision=rev AND preferences=prefs;
    IF FOUND THEN RETURN existing; END IF;
    IF (SELECT count(*) FROM calendar_bookings WHERE tenant_id=t AND owner_id=u
      AND state='pending' AND expires_at>clock_timestamp())>=50 THEN RETURN conflict; END IF;
    INSERT INTO calendar_bookings(tenant_id,owner_id,title,description,starts_at,zone_name,
      duration_minutes,study,study_deadline,preferences,calendar_revision)
      VALUES(t,u,b.title,b.description,b.starts_at,b.zone_name,b.duration_minutes,
             b.study,g.deadline,prefs,rev) RETURNING * INTO b;
  ELSE
    IF b.expires_at<=clock_timestamp() THEN RETURN expired; END IF;
    INSERT INTO events(tenant_id,created_by_subject_id,title,description,date,time,
      starts_at,event_timezone,duration_minutes,analytics_tenant_token,analytics_subject_token)
      VALUES(t,u,b.title,b.description,wall::date,wall::time,b.starts_at,b.zone_name,
             b.duration_minutes,p->>'tenant_token',p->>'subject_token') RETURNING id INTO booked;
    UPDATE calendar_bookings SET state=decision,decision_key=k,event_id=booked
      WHERE booking_id=b.booking_id RETURNING * INTO b;
  END IF;
  RETURN booking_summary(b);
EXCEPTION WHEN data_exception THEN RETURN invalid;
  WHEN check_violation OR unique_violation THEN RETURN conflict;
END
$$;
REVOKE ALL ON FUNCTION booking_command(uuid,uuid,text,jsonb) FROM PUBLIC;

-- Preserve the original planner and review result shapes. Read booked events
-- by instant, and resolve only legacy events using the current preference.
CREATE OR REPLACE FUNCTION learning_command(t uuid,u uuid,op text,p jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp SET timezone='UTC' AS $$
DECLARE
  g task_goals%ROWTYPE;
  gid uuid;
  anchor timestamptz;
  result jsonb;
  invalid CONSTANT jsonb := '{"error":"invalid"}';
BEGIN
  IF COALESCE(runtime_role(t,u),'') NOT IN ('member','admin','owner') THEN
    RETURN '{"error":"forbidden"}';
  END IF;
  IF op IS DISTINCT FROM 'learning_inputs' THEN RETURN booking_command(t,u,op,p); END IF;
  IF jsonb_typeof(p) IS DISTINCT FROM 'object'
    OR p-'goal_id'<>'{}'::jsonb OR jsonb_typeof(p->'goal_id') IS DISTINCT FROM 'string'
    THEN RETURN invalid;
  END IF;
  gid:=(p->>'goal_id')::uuid;
  SELECT * INTO g FROM task_goals WHERE goal_id=gid AND tenant_id=t AND owner_id=u FOR SHARE;
  IF NOT FOUND THEN RETURN '{"error":"not_found"}'; END IF;
  IF g.state<>'active' THEN RETURN '{"error":"conflict"}'; END IF;
  anchor:=clock_timestamp();

  -- All inputs come from one snapshot. Only confirmed, unexpired preferences
  -- can define local wall time. Include ongoing and cross-midnight events.
  WITH prefs AS MATERIALIZED (
    SELECT COALESCE(max(value) FILTER(WHERE topic='timezone'),'UTC') AS zone_name,
           COALESCE(max(value) FILTER(WHERE topic='work_hours'),'09:00-18:00') AS hours
    FROM scoped_memories WHERE tenant_id=t AND owner_id=u AND source='user_confirmed'
      AND kind IN ('fact','preference') AND expires_at>anchor
  ), plan AS (
    SELECT COALESCE(jsonb_agg(jsonb_build_object(
        'task_id',i.id,'title',COALESCE(NULLIF(left(btrim(a.title),180),''),'Untitled task'))
        ORDER BY i.pos) FILTER(WHERE a.status<>'done'),'[]'::jsonb) AS unfinished,
      COALESCE(jsonb_agg(i.id ORDER BY i.pos) FILTER(WHERE a.id IS NULL),'[]'::jsonb) AS missing
    FROM unnest(g.task_ids) WITH ORDINALITY i(id,pos)
    LEFT JOIN tasks a ON a.id=i.id AND a.tenant_id=t AND a.created_by_subject_id=u
  ), calendar AS (
    SELECT COALESCE(e.starts_at,(e.date+e.time) AT TIME ZONE prefs.zone_name) AS starts,
      make_interval(mins=>e.duration_minutes) AS duration
    FROM events e CROSS JOIN prefs WHERE e.tenant_id=t AND e.created_by_subject_id=u
      AND e.date<=(anchor AT TIME ZONE 'UTC')::date+32
  ), overlaps_window AS (
    SELECT starts,starts+duration AS ends FROM calendar
    WHERE starts<anchor+interval '744 hours' AND starts+duration>anchor LIMIT 501
  ), schedule AS (
    SELECT count(*) AS total,COALESCE(jsonb_agg(
      jsonb_build_object('start',starts,'end',ends) ORDER BY starts,ends),'[]'::jsonb) AS busy
    FROM overlaps_window
  )
  SELECT CASE WHEN schedule.total>500 THEN '{"error":"conflict"}'::jsonb
    ELSE jsonb_build_object(
      'goal_id',gid,'version',g.version,'outcome',g.outcome,'deadline',g.deadline,'now',anchor,
      'checks_left',g.max_checks-g.checks_used,'timezone',prefs.zone_name,'work_hours',prefs.hours,
      'tasks',plan.unfinished,'missing_ids',plan.missing,'busy',schedule.busy) END
    INTO result FROM prefs CROSS JOIN plan CROSS JOIN schedule;
  RETURN result;
EXCEPTION WHEN invalid_text_representation OR datetime_field_overflow THEN RETURN invalid;
END
$$;
REVOKE ALL ON FUNCTION learning_command(uuid,uuid,text,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION learning_command(uuid,uuid,text,jsonb) TO productivity_app;

CREATE OR REPLACE FUNCTION review_facts(g task_goals, instant timestamptz, specialist text)
RETURNS jsonb LANGUAGE plpgsql STABLE SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE facts jsonb; zone_name text;
BEGIN
  IF specialist='tasks' THEN
    SELECT jsonb_build_object('total',cardinality(g.task_ids),
      'missing',cardinality(g.task_ids)-count(*),
      'done',count(*) FILTER(WHERE status='done'),
      'remaining',count(*) FILTER(WHERE status<>'done')) INTO facts
    FROM tasks WHERE tenant_id=g.tenant_id AND created_by_subject_id=g.owner_id
      AND id=ANY(g.task_ids);
  ELSIF specialist='calendar' THEN
    SELECT value INTO zone_name FROM scoped_memories
      WHERE tenant_id=g.tenant_id AND owner_id=g.owner_id AND topic='timezone'
        AND kind='fact' AND source='user_confirmed' AND expires_at>statement_timestamp();
    WITH windows AS (
      SELECT COALESCE(e.starts_at,(e.date+e.time) AT TIME ZONE COALESCE(zone_name,'UTC')) AS starts,
             make_interval(mins=>e.duration_minutes) AS duration
      FROM events e WHERE e.tenant_id=g.tenant_id AND e.created_by_subject_id=g.owner_id
    )
    SELECT jsonb_build_object(
      'events',count(*) FILTER(WHERE starts<LEAST(instant+interval '7 days',g.deadline)
        AND starts+duration>instant AND g.deadline>instant),
      'deadline_conflicts',count(*) FILTER(WHERE starts<g.deadline
        AND starts+duration>g.deadline-interval '1 hour')) INTO facts
    FROM windows;
  END IF;
  RETURN facts;
END
$$;
REVOKE ALL ON FUNCTION review_facts(task_goals,timestamptz,text) FROM PUBLIC;
