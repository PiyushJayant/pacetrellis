-- Read-only task and calendar specialists. Persist their evidence separately
-- so neither specialist needs the other's lock, data, or authority.
CREATE TABLE goal_reviews (
  review_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL, owner_id uuid NOT NULL, goal_id uuid NOT NULL,
  FOREIGN KEY(tenant_id,owner_id,goal_id)
    REFERENCES task_goals(tenant_id,owner_id,goal_id) ON DELETE CASCADE,
  request_key uuid NOT NULL, UNIQUE(tenant_id,owner_id,request_key),
  revision integer NOT NULL CHECK(revision BETWEEN 1 AND 32), UNIQUE(goal_id,revision),
  goal_version bigint NOT NULL, deadline timestamptz NOT NULL,
  state text NOT NULL DEFAULT 'pending'
    CHECK(state IN ('pending','running','completed','cancelled','failed','stale')),
  attempts integer NOT NULL DEFAULT 0 CHECK(attempts BETWEEN 0 AND 3),
  lease_id uuid, lease_until timestamptz, round_at timestamptz,
  recommendation text CHECK(recommendation IN
    ('inspect_missing','verify_completion','reschedule','split_work','continue')),
  CHECK((state='running')=(lease_until IS NOT NULL)),
  CHECK((state='completed')=(recommendation IS NOT NULL))
);
CREATE UNIQUE INDEX one_open_review ON goal_reviews(goal_id) WHERE state IN ('pending','running');
CREATE TABLE review_observations (
  review_id uuid REFERENCES goal_reviews ON DELETE CASCADE,
  attempt integer CHECK(attempt BETWEEN 1 AND 3),
  specialist text CHECK(specialist IN ('tasks','calendar')),
  facts jsonb NOT NULL, PRIMARY KEY(review_id,attempt,specialist)
);
REVOKE ALL ON goal_reviews,review_observations FROM PUBLIC,productivity_app,productivity_dispatch;

-- Use a fixed reference instant for both parallel observations and the join.
-- Calendar wall times follow the user's confirmed zone or UTC.
CREATE FUNCTION review_facts(g task_goals, instant timestamptz, specialist text)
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
      SELECT (e.date+e.time) AT TIME ZONE COALESCE(zone_name,'UTC') AS starts,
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

CREATE FUNCTION review_command(t uuid,u uuid,op text,p jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE
  r goal_reviews%ROWTYPE; g task_goals%ROWTYPE;
  rid uuid; gid uuid; k uuid; token uuid; rev integer; kind text;
  work jsonb; agenda jsonb; choice text;
  invalid CONSTANT jsonb := '{"error":"invalid"}';
  conflict CONSTANT jsonb := '{"error":"conflict"}';
  absent CONSTANT jsonb := '{"error":"not_found"}';
BEGIN
  IF COALESCE(runtime_role(t,u),'') NOT IN ('owner','member','admin') THEN
    RETURN '{"error":"forbidden"}';
  END IF;
  IF jsonb_typeof(p) IS DISTINCT FROM 'object' OR op IS NULL OR op NOT IN
    ('review_start','review_get','review_claim','review_tasks','review_calendar',
     'review_finish','review_cancel') THEN RETURN invalid; END IF;
  IF op='review_start' THEN
    gid:=(p->>'goal_id')::uuid;
    k:=(p->>'key')::uuid;
    IF gid IS NULL OR k IS NULL OR p-ARRAY['goal_id','key']<>'{}'::jsonb THEN RETURN invalid; END IF;
    SELECT * INTO g FROM task_goals WHERE goal_id=gid AND tenant_id=t AND owner_id=u FOR UPDATE;
    IF NOT FOUND THEN RETURN absent; END IF;
    SELECT * INTO r FROM goal_reviews WHERE tenant_id=t AND owner_id=u AND request_key=k;
    IF FOUND THEN
      IF r.goal_id<>gid THEN RETURN conflict; END IF;
    ELSE
      IF g.state<>'active' THEN RETURN conflict; END IF;
      UPDATE goal_reviews SET state='stale',lease_until=NULL,lease_id=NULL
        WHERE goal_id=gid AND state IN ('pending','running') AND goal_version<>g.version;
      SELECT COALESCE(max(revision),0)+1 INTO rev FROM goal_reviews WHERE goal_id=gid;
      IF rev>32 THEN RETURN conflict; END IF;
      INSERT INTO goal_reviews(tenant_id,owner_id,goal_id,request_key,revision,goal_version,deadline)
        VALUES(t,u,gid,k,rev,g.version,g.deadline) RETURNING * INTO r;
    END IF;
  ELSE
    rid:=(p->>'review_id')::uuid;
    IF rid IS NULL THEN RETURN invalid; END IF;
    IF op IN ('review_tasks','review_calendar','review_finish') THEN
      token:=(p->>'lease_id')::uuid;
      IF token IS NULL OR p-ARRAY['review_id','lease_id']<>'{}'::jsonb THEN RETURN invalid; END IF;
    ELSIF p-'review_id'<>'{}'::jsonb THEN RETURN invalid;
    END IF;
    SELECT goal_id INTO gid FROM goal_reviews WHERE review_id=rid AND tenant_id=t AND owner_id=u;
    IF NOT FOUND THEN RETURN absent; END IF;
    SELECT * INTO g FROM task_goals WHERE goal_id=gid AND tenant_id=t AND owner_id=u FOR SHARE;
    IF NOT FOUND THEN RETURN absent; END IF;
    IF op IN ('review_get','review_tasks','review_calendar') THEN
      SELECT * INTO r FROM goal_reviews WHERE review_id=rid FOR SHARE;
    ELSE
      SELECT * INTO r FROM goal_reviews WHERE review_id=rid FOR UPDATE;
    END IF;
    IF NOT FOUND THEN RETURN absent; END IF;
  END IF;

  IF r.goal_version<>g.version OR g.state<>'active' THEN
    IF op='review_claim' THEN RETURN '{"idle":true}'; END IF;
    IF op NOT IN ('review_get','review_start') THEN RETURN conflict; END IF;
    r.state:='stale';
  ELSIF op='review_cancel' THEN
    IF r.state NOT IN ('pending','running','cancelled') THEN RETURN conflict; END IF;
    UPDATE goal_reviews SET state='cancelled',lease_id=NULL,lease_until=NULL
      WHERE review_id=rid RETURNING * INTO r;
  ELSIF op='review_claim' THEN
    IF r.state NOT IN ('pending','running') OR r.lease_until>clock_timestamp() THEN
      RETURN '{"idle":true}';
    END IF;
    IF r.attempts>=3 THEN
      UPDATE goal_reviews SET state='failed',lease_until=NULL,lease_id=NULL WHERE review_id=rid;
      RETURN '{"idle":true}';
    END IF;
    UPDATE goal_reviews SET state='running',attempts=attempts+1,lease_id=gen_random_uuid(),
      round_at=clock_timestamp(),lease_until=clock_timestamp()+interval '30 seconds'
      WHERE review_id=rid RETURNING * INTO r;
    RETURN jsonb_build_object('review_id',rid,'lease_id',r.lease_id);
  ELSIF token IS NOT NULL THEN
    IF r.lease_id IS DISTINCT FROM token OR r.state NOT IN ('running','completed')
      THEN RETURN conflict; END IF;
    IF r.lease_until<=clock_timestamp() THEN RETURN '{"error":"expired"}'; END IF;
    IF op IN ('review_tasks','review_calendar') THEN
      kind:=substr(op,8);
      IF r.state='running' THEN
        INSERT INTO review_observations VALUES(rid,r.attempts,kind,review_facts(g,r.round_at,kind))
          ON CONFLICT DO NOTHING;
      END IF;
      RETURN '{"recorded":true}';
    END IF;
  END IF;
  IF r.state='completed' OR op='review_finish' THEN
    SELECT facts INTO work FROM review_observations WHERE review_id=r.review_id
      AND attempt=r.attempts AND specialist='tasks';
    SELECT facts INTO agenda FROM review_observations WHERE review_id=r.review_id
      AND attempt=r.attempts AND specialist='calendar';
    IF work IS NULL OR agenda IS NULL THEN RETURN conflict; END IF;
    IF r.state='running' THEN
      -- Recheck changing facts in a single statement before publishing the join.
      IF work<>review_facts(g,r.round_at,'tasks') OR agenda<>review_facts(g,r.round_at,'calendar') THEN
        UPDATE goal_reviews SET state='stale',lease_id=NULL,lease_until=NULL
          WHERE review_id=rid RETURNING * INTO r;
      ELSE
        choice:=CASE
          WHEN (work->>'missing')::int>0 THEN 'inspect_missing'
          WHEN (work->>'remaining')::int=0 THEN 'verify_completion'
          WHEN g.deadline<=clock_timestamp() OR (agenda->>'deadline_conflicts')::int>0 THEN 'reschedule'
          WHEN (work->>'remaining')::int>1 THEN 'split_work'
          ELSE 'continue' END;
        UPDATE goal_reviews SET state='completed',recommendation=choice,lease_until=NULL
          WHERE review_id=rid RETURNING * INTO r;
      END IF;
    END IF;
  END IF;
  RETURN jsonb_build_object('review_id',r.review_id,'goal_id',r.goal_id,
    'revision',r.revision,'goal_version',r.goal_version,'state',r.state,
    'attempts',r.attempts,'deadline',r.deadline,
    'tasks',CASE WHEN r.state='completed' THEN work END,
    'calendar',CASE WHEN r.state='completed' THEN agenda END,
    'recommendation',CASE WHEN r.state='completed' THEN r.recommendation END);
EXCEPTION WHEN data_exception THEN RETURN invalid;
  WHEN unique_violation OR check_violation THEN RETURN conflict;
END
$$;
REVOKE ALL ON FUNCTION review_command(uuid,uuid,text,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION review_command(uuid,uuid,text,jsonb) TO productivity_app;
