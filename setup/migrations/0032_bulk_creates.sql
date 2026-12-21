-- One ordered batch, one owner-bound key, one transaction. Reuse the original
-- command's field checks, embedding and ledger triggers for each position.
ALTER TABLE create_receipts
  DROP CONSTRAINT create_receipts_operation_check,
  ALTER COLUMN resource_id DROP NOT NULL,
  ADD COLUMN batch_items jsonb,
  ADD CONSTRAINT create_receipt_shape CHECK (
    (operation IN ('create_task','create_note') AND resource_id IS NOT NULL AND batch_items IS NULL)
    OR (operation='create_batch' AND resource_id IS NULL AND batch_items IS NOT NULL
        AND jsonb_typeof(batch_items)='array' AND jsonb_array_length(batch_items) BETWEEN 1 AND 32)
  );

ALTER FUNCTION create_command(uuid,uuid,text,jsonb) RENAME TO create_one;
REVOKE ALL ON FUNCTION create_one(uuid,uuid,text,jsonb) FROM PUBLIC, productivity_app;

CREATE FUNCTION create_command(t uuid,u uuid,op text,p jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE
  k uuid;
  digest bytea;
  stored create_receipts%ROWTYPE;
  item jsonb;
  child uuid;
  result jsonb;
  entries jsonb := '[]';
  invalid CONSTANT jsonb := '{"error":"invalid"}';
BEGIN
  IF op IS DISTINCT FROM 'create_batch' THEN RETURN create_one(t,u,op,p); END IF;
  IF COALESCE(runtime_role(t,u),'') NOT IN ('owner','admin','member') THEN
    RETURN '{"error":"forbidden"}';
  END IF;
  IF jsonb_typeof(p) IS DISTINCT FROM 'object'
    OR jsonb_typeof(p->'args') IS DISTINCT FROM 'array'
    OR jsonb_typeof(p->'key') IS DISTINCT FROM 'string'
    OR jsonb_typeof(p->'tenant_token') IS DISTINCT FROM 'string'
    OR jsonb_typeof(p->'subject_token') IS DISTINCT FROM 'string'
    OR p->>'tenant_token' !~ '^[0-9a-f]{64}$' OR p->>'subject_token' !~ '^[0-9a-f]{64}$'
    OR p-ARRAY['key','args','tenant_token','subject_token']<>'{}'
    OR jsonb_array_length(p->'args') NOT BETWEEN 1 AND 32
    OR octet_length((p->'args')::text)>524288 THEN RETURN invalid; END IF;
  k := (p->>'key')::uuid;
  digest := sha256(convert_to(jsonb_build_array(t,u,k,op,p->'args')::text,'UTF8'));
  PERFORM pg_advisory_xact_lock(hashtextextended(t::text || u::text || k::text,28));
  SELECT * INTO stored FROM create_receipts
    WHERE tenant_id=t AND owner_id=u AND request_key=k;
  IF FOUND THEN
    IF stored.operation<>op OR stored.fingerprint<>digest THEN RETURN '{"error":"conflict"}'; END IF;
    RETURN jsonb_build_object('items',stored.batch_items,'key',k,'replayed',true);
  END IF;
  FOR item IN SELECT value FROM jsonb_array_elements(p->'args') LOOP
    IF jsonb_typeof(item) IS DISTINCT FROM 'object'
       OR item-ARRAY['operation','args']<>'{}'
       OR COALESCE(item->>'operation','') NOT IN ('create_task','create_note')
    THEN RAISE invalid_parameter_value; END IF;
    child := gen_random_uuid();
    result := create_one(t,u,item->>'operation',p || jsonb_build_object(
        'key',child,'args',item->'args'));
    -- Raising here rolls back all earlier items including their ledger rows.
    IF result->'replayed' IS DISTINCT FROM 'false'::jsonb THEN
      RAISE invalid_parameter_value;
    END IF;
    entries := entries || jsonb_build_array(result-ARRAY['key','replayed']);
    DELETE FROM create_receipts WHERE tenant_id=t AND owner_id=u AND request_key=child;
  END LOOP;
  INSERT INTO create_receipts(tenant_id,owner_id,request_key,operation,fingerprint,batch_items)
    VALUES(t,u,k,op,digest,entries);
  RETURN jsonb_build_object('items',entries,'key',k,'replayed',false);
EXCEPTION WHEN data_exception THEN RETURN invalid;
END
$$;
REVOKE ALL ON FUNCTION create_command(uuid,uuid,text,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION create_command(uuid,uuid,text,jsonb) TO productivity_app;
