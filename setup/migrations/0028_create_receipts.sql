-- Keep only the identity of a committed creation and its request fingerprint.
-- A deleted task or note must not be recreated by a lost-response retry.
CREATE TABLE create_receipts (
  tenant_id uuid NOT NULL, owner_id uuid NOT NULL, request_key uuid NOT NULL,
  operation text NOT NULL CHECK (operation IN ('create_task','create_note')),
  fingerprint bytea NOT NULL CHECK (octet_length(fingerprint) = 32),
  resource_id bigint NOT NULL CHECK (resource_id > 0),
  created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  PRIMARY KEY (tenant_id,owner_id,request_key),
  FOREIGN KEY (tenant_id,owner_id) REFERENCES tenant_memberships ON DELETE CASCADE
);
REVOKE ALL ON create_receipts FROM PUBLIC, productivity_app;

CREATE FUNCTION create_command(t uuid, u uuid, op text, p jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE
  a jsonb := p->'args';
  k uuid;
  input_hash bytea;
  receipt create_receipts%ROWTYPE;
  target_id bigint;
  invalid CONSTANT jsonb := '{"error":"invalid"}';
  conflict CONSTANT jsonb := '{"error":"conflict"}';
BEGIN
  -- Locks the active tenant, subject and membership for both execution and replay.
  IF COALESCE(runtime_role(t,u),'') NOT IN ('owner','admin','member') THEN
    RETURN '{"error":"forbidden"}';
  END IF;
  IF COALESCE(op,'') NOT IN ('create_task','create_note')
      OR jsonb_typeof(p) IS DISTINCT FROM 'object'
      OR jsonb_typeof(a) IS DISTINCT FROM 'object' THEN RETURN invalid; END IF;
  IF p - ARRAY['key','args','tenant_token','subject_token'] <> '{}'
      OR jsonb_typeof(p->'key') IS DISTINCT FROM 'string'
      OR jsonb_typeof(p->'tenant_token') IS DISTINCT FROM 'string'
      OR jsonb_typeof(p->'subject_token') IS DISTINCT FROM 'string'
      OR p->>'tenant_token' !~ '^[0-9a-f]{64}$' OR p->>'subject_token' !~ '^[0-9a-f]{64}$'
      OR EXISTS(SELECT 1 FROM jsonb_each(a) WHERE jsonb_typeof(value)<>'string')
      OR COALESCE(a->>'title','') !~ '[^[:space:]]' OR length(a->>'title')>256 THEN
    RETURN invalid;
  END IF;
  k := (p->>'key')::uuid;
  IF op='create_task' THEN
    IF NOT a ?& ARRAY['description','priority','due_date','due_at']
       OR a-ARRAY['title','description','priority','due_date','due_at'] <> '{}'
       OR length(a->>'description')>4096 OR a->>'priority' NOT IN ('low','medium','high')
       OR (a->>'due_date'<>'' AND a->>'due_date' !~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$')
       OR (a->>'due_at'<>'' AND (a->>'due_date'='' OR
         a->>'due_at' !~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}([.][0-9]{1,6})?Z$'))
       THEN RETURN invalid; END IF;
  ELSE
    IF NOT a ?& ARRAY['content','tags'] OR a-ARRAY['title','content','tags']<>'{}'
       OR a->>'content' !~ '[^[:space:]]' OR length(a->>'content')>65536
       OR length(a->>'tags')>1024 THEN RETURN invalid; END IF;
  END IF;

  -- Canonical JSONB ignores object key order. Operational tokens can rotate
  -- without turning a replay into a new creation.
  input_hash := sha256(convert_to(jsonb_build_array(t,u,k,op,a)::text,'UTF8'));
  PERFORM pg_advisory_xact_lock(hashtextextended(t::text || u::text || k::text,28));
  SELECT * INTO receipt FROM create_receipts
    WHERE tenant_id=t AND owner_id=u AND request_key=k;
  IF FOUND THEN
    IF receipt.operation<>op OR receipt.fingerprint<>input_hash THEN RETURN conflict; END IF;
    RETURN jsonb_build_object('operation',op,'key',k,'id',receipt.resource_id,'replayed',true);
  END IF;

  IF op='create_task' THEN
    INSERT INTO tasks(title,description,priority,due_date,due_at,tenant_id,
      created_by_subject_id,analytics_tenant_token,analytics_subject_token)
    VALUES(a->>'title',a->>'description',a->>'priority',NULLIF(a->>'due_date','')::date,
      NULLIF(a->>'due_at','')::timestamptz,t,u,p->>'tenant_token',p->>'subject_token')
    RETURNING id INTO target_id;
  ELSE
    INSERT INTO notes(title,content,tags,embedding,tenant_id,
      created_by_subject_id,analytics_tenant_token,analytics_subject_token)
    VALUES(a->>'title',a->>'content',a->>'tags',
      google_ml.embedding('__EMBEDDING_MODEL__',(a->>'title') || ' ' || (a->>'content'))::vector,
      t,u,p->>'tenant_token',p->>'subject_token')
    RETURNING id INTO target_id;
  END IF;
  INSERT INTO create_receipts(tenant_id,owner_id,request_key,operation,fingerprint,resource_id)
    VALUES(t,u,k,op,input_hash,target_id);
  RETURN jsonb_build_object('operation',op,'key',k,'id',target_id,'replayed',false);
EXCEPTION WHEN data_exception THEN RETURN invalid;
  WHEN check_violation OR unique_violation THEN RETURN conflict;
END
$$;
REVOKE ALL ON FUNCTION create_command(uuid,uuid,text,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION create_command(uuid,uuid,text,jsonb) TO productivity_app;
