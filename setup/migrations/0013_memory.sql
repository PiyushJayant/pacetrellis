-- No message, note or model-supplied text enters this table. A correction
-- replaces its old value and all derived evidence in one transaction.
CREATE TABLE scoped_memories (
  tenant_id uuid NOT NULL, owner_id uuid NOT NULL, topic text NOT NULL,
  value text NOT NULL, kind text NOT NULL, source text NOT NULL,
  version bigint NOT NULL DEFAULT nextval('runtime_revision'),
  evidence_days date[] NOT NULL DEFAULT '{}',
  updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  expires_at timestamptz NOT NULL,
  PRIMARY KEY(tenant_id,owner_id,topic),
  FOREIGN KEY(tenant_id,owner_id) REFERENCES tenant_memberships ON DELETE CASCADE,
  CHECK(topic IN ('timezone','language','time_format','work_hours')),
  CHECK(length(value) BETWEEN 1 AND 64),
  CHECK((kind IN ('fact','preference') AND source='user_confirmed'
         AND cardinality(evidence_days)=0)
     OR (kind IN ('observation','inference') AND source='user_observations'
         AND cardinality(evidence_days) BETWEEN 1 AND 3))
);
CREATE INDEX memory_expiry ON scoped_memories(expires_at);
CREATE INDEX memory_pending ON scoped_memories(updated_at)
  WHERE kind='observation' AND cardinality(evidence_days)=3;
REVOKE ALL ON scoped_memories FROM PUBLIC, productivity_app;

CREATE FUNCTION memory_command(t uuid,u uuid,op text,p jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE
  m scoped_memories%ROWTYPE;
  field_name text := p->>'topic';
  val text := p->>'value';
  days int;
  today date := (statement_timestamp() AT TIME ZONE 'UTC')::date;
  observed boolean;
  evidence date[] := '{}';
  expiry timestamptz;
  invalid CONSTANT jsonb := '{"error":"invalid"}';
BEGIN
  IF COALESCE(runtime_role(t,u),'') NOT IN ('owner','admin','member') THEN
    RETURN '{"error":"forbidden"}';
  END IF;
  IF jsonb_typeof(p) IS DISTINCT FROM 'object' THEN RETURN invalid; END IF;
  IF op IN ('memory_search','memory_export') THEN
    IF (op='memory_export' AND p<>'{}') OR (op='memory_search' AND
      (p-'topics'<>'{}' OR jsonb_typeof(p->'topics') IS DISTINCT FROM 'array'
       OR jsonb_array_length(p->'topics')>4)) THEN RETURN invalid; END IF;
    RETURN jsonb_build_object('memories',COALESCE((
      SELECT jsonb_agg(to_jsonb(s)-ARRAY['tenant_id','owner_id'] ORDER BY topic)
      FROM scoped_memories s WHERE tenant_id=t AND owner_id=u
        AND expires_at>clock_timestamp() AND (op='memory_export' OR
          (kind IN ('fact','preference') AND p->'topics' ? topic))
    ),'[]'::jsonb));
  END IF;
  IF COALESCE(field_name,'') NOT IN ('timezone','language','time_format','work_hours')
     OR jsonb_typeof(p->'version') IS DISTINCT FROM 'number'
     OR p->>'version' !~ '^[0-9]+$' THEN RETURN invalid; END IF;
  PERFORM pg_advisory_xact_lock(hashtextextended(t::text || u::text || field_name,13));
  SELECT * INTO m FROM scoped_memories
    WHERE tenant_id=t AND owner_id=u AND topic=field_name FOR UPDATE;
  IF m.expires_at<=clock_timestamp() THEN
    DELETE FROM scoped_memories WHERE tenant_id=t AND owner_id=u AND topic=field_name;
    m := NULL;
  END IF;
  IF COALESCE(m.version,0)<>(p->>'version')::bigint THEN RETURN '{"error":"conflict"}'; END IF;
  IF op='memory_delete' THEN
    IF p->>'confirmation' IS DISTINCT FROM 'FORGET_MEMORY'
       OR p-ARRAY['topic','version','confirmation']<>'{}' THEN RETURN invalid; END IF;
    DELETE FROM scoped_memories WHERE tenant_id=t AND owner_id=u AND topic=field_name;
    RETURN '{"deleted":true}';
  END IF;
  IF op IS DISTINCT FROM 'memory_save' OR
    p-ARRAY['topic','value','version','confirmation','ttl_days']<>'{}' OR
    COALESCE(p->>'confirmation','') NOT IN ('SAVE_MEMORY','RECORD_OBSERVATION')
    OR jsonb_typeof(p->'value') IS DISTINCT FROM 'string'
    OR jsonb_typeof(p->'ttl_days') IS DISTINCT FROM 'number'
    OR p->>'ttl_days' !~ '^[0-9]+$' THEN RETURN invalid; END IF;
  IF NOT (CASE field_name
    WHEN 'timezone' THEN val ~ '^(UTC|[A-Za-z_]+/[A-Za-z_0-9+/-]+)$'
        AND EXISTS(SELECT 1 FROM pg_timezone_names WHERE name=val)
    WHEN 'language' THEN val IN ('en','hi','es','fr','de','ja','pt')
    WHEN 'time_format' THEN val IN ('12h','24h')
    WHEN 'work_hours' THEN val ~ '^([01][0-9]|2[0-3]):[0-5][0-9]-([01][0-9]|2[0-3]):[0-5][0-9]$'
        AND left(val,5)<right(val,5)
    ELSE false END) THEN RETURN invalid; END IF;
  days := (p->>'ttl_days')::int;
  IF days NOT BETWEEN 1 AND 90 THEN RETURN invalid; END IF;
  expiry := clock_timestamp() + make_interval(days=>days);
  observed := p->>'confirmation'='RECORD_OBSERVATION';
  IF observed THEN
    -- A retry cannot add evidence. Neither can an observation override a fact.
    IF m.kind IN ('fact','preference','inference') THEN RETURN '{"error":"conflict"}'; END IF;
    evidence := ARRAY[today];
    IF m.value=val THEN
      evidence := m.evidence_days;
      IF NOT today=ANY(evidence) AND cardinality(evidence)<3 THEN
        evidence := array_append(evidence,today);
      END IF;
      expiry := least(m.expires_at,expiry);
    END IF;
  END IF;
  INSERT INTO scoped_memories(tenant_id,owner_id,topic,value,kind,source,evidence_days,expires_at)
    VALUES(t,u,field_name,val,
      CASE WHEN observed THEN 'observation' WHEN field_name='timezone' THEN 'fact'
           ELSE 'preference' END,
      CASE WHEN observed THEN 'user_observations' ELSE 'user_confirmed' END,evidence,expiry)
    ON CONFLICT(tenant_id,owner_id,topic) DO UPDATE SET
      value=excluded.value, kind=excluded.kind, source=excluded.source,
      evidence_days=excluded.evidence_days, expires_at=excluded.expires_at,
      version=excluded.version,updated_at=excluded.updated_at RETURNING * INTO m;
  RETURN jsonb_build_object('memories',jsonb_build_array(to_jsonb(m)-ARRAY['tenant_id','owner_id']));
EXCEPTION WHEN data_exception OR check_violation THEN RETURN invalid;
END
$$;
REVOKE ALL ON FUNCTION memory_command(uuid,uuid,text,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION memory_command(uuid,uuid,text,jsonb) TO productivity_app;

-- Called only by the private scanner. Suggestions remain invisible to ADK
-- until a human explicitly saves the exact value at its current revision.
CREATE FUNCTION consolidate_memories(lim integer) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE n integer;
BEGIN
  IF lim IS NULL OR lim NOT BETWEEN 1 AND 100 THEN RAISE invalid_parameter_value; END IF;
  DELETE FROM scoped_memories WHERE ctid IN (
    SELECT ctid FROM scoped_memories WHERE expires_at<=statement_timestamp()
      ORDER BY expires_at LIMIT lim FOR UPDATE SKIP LOCKED);
  UPDATE scoped_memories SET kind='inference',version=nextval('runtime_revision'),
    updated_at=clock_timestamp() WHERE ctid IN (
      SELECT ctid FROM scoped_memories WHERE kind='observation' AND cardinality(evidence_days)=3
        AND expires_at>statement_timestamp()
        AND tenant_actor_role(tenant_id,owner_id) IN ('member','admin','owner')
      ORDER BY updated_at LIMIT lim FOR UPDATE SKIP LOCKED);
  GET DIAGNOSTICS n = ROW_COUNT;
  RETURN n;
END
$$;
REVOKE ALL ON FUNCTION consolidate_memories(integer) FROM PUBLIC, productivity_app;
