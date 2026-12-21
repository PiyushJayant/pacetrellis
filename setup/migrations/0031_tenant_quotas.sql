-- Owner-managed limits apply to every replica. A call consumes one unit,
-- including a tool intercepted by the approval layer or a failed model call.
CREATE TABLE public.tenant_quotas (
  tenant_id uuid PRIMARY KEY REFERENCES tenants(id) ON DELETE CASCADE,
  max_calls integer NOT NULL DEFAULT 1000 CHECK (max_calls > 0),
  max_tokens bigint NOT NULL DEFAULT 1000000 CHECK (max_tokens > 0)
);

CREATE TABLE public.quota_days (
  tenant_id uuid NOT NULL REFERENCES tenant_quotas ON DELETE CASCADE,
  day_utc date NOT NULL,
  calls integer NOT NULL DEFAULT 0 CHECK (calls >= 0),
  tokens bigint NOT NULL DEFAULT 0 CHECK (tokens >= 0),
  PRIMARY KEY (tenant_id,day_utc)
);

CREATE TABLE public.quota_receipts (
  tenant_id uuid NOT NULL,
  owner_id uuid NOT NULL,
  request_key uuid NOT NULL,
  day_utc date NOT NULL,
  kind text NOT NULL CHECK (kind IN ('model','tool')),
  reserved integer NOT NULL CHECK (reserved >= 0),
  observed integer NOT NULL DEFAULT 0 CHECK (observed >= 0),
  settled boolean NOT NULL,
  PRIMARY KEY (tenant_id,owner_id,request_key),
  FOREIGN KEY (tenant_id,owner_id) REFERENCES tenant_memberships ON DELETE CASCADE,
  FOREIGN KEY (tenant_id,day_utc) REFERENCES quota_days
);
CREATE INDEX quota_receipts_expiry ON public.quota_receipts(tenant_id,day_utc);
REVOKE ALL ON public.tenant_quotas, public.quota_days, public.quota_receipts
  FROM PUBLIC, productivity_app;

CREATE FUNCTION public.quota_command(t uuid,u uuid,op text,p jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE
  k uuid;
  n integer;
  today date;
  limits tenant_quotas%ROWTYPE;
  receipt quota_receipts%ROWTYPE;
  old_charge integer;
  new_charge integer;
  invalid CONSTANT jsonb := '{"error":"invalid"}';
BEGIN
  IF runtime_role(t,u) IS NULL THEN RETURN '{"error":"forbidden"}'; END IF;
  IF jsonb_typeof(p) IS DISTINCT FROM 'object'
     OR jsonb_typeof(p->'key') IS DISTINCT FROM 'string'
     OR jsonb_typeof(p->'tokens') IS DISTINCT FROM 'number'
     OR p->>'tokens' !~ '^[0-9]{1,9}$' THEN RETURN invalid; END IF;
  k := (p->>'key')::uuid;
  n := (p->>'tokens')::integer;
  IF op='quota_reserve' THEN
    IF p-ARRAY['key','kind','tokens'] <> '{}'
       OR COALESCE(p->>'kind','') NOT IN ('model','tool')
       OR (p->>'kind'='tool') <> (n=0) THEN RETURN invalid; END IF;
  ELSIF op='quota_settle' THEN
    IF p-ARRAY['key','final','tokens'] <> '{}'
       OR jsonb_typeof(p->'final') IS DISTINCT FROM 'boolean' THEN RETURN invalid; END IF;
  ELSE RETURN invalid;
  END IF;

  -- One lock order across all members, reservations, settlements and UTC dates.
  INSERT INTO tenant_quotas(tenant_id) VALUES(t) ON CONFLICT DO NOTHING;
  SELECT * INTO limits FROM tenant_quotas WHERE tenant_id=t FOR UPDATE;
  today := (clock_timestamp() AT TIME ZONE 'UTC')::date;
  SELECT * INTO receipt FROM quota_receipts
    WHERE tenant_id=t AND owner_id=u AND request_key=k FOR UPDATE;
  IF op='quota_settle' THEN
    IF NOT FOUND THEN RETURN '{"error":"not_found"}'; END IF;
    IF receipt.day_utc<today-7 THEN RETURN '{"error":"expired"}'; END IF;
    IF receipt.kind<>'model' THEN RETURN invalid; END IF;
    -- Keep the hold through cancellation or missing final metadata. Reports
    -- carry cumulative usage, including corrections after a final response.
    old_charge := CASE WHEN receipt.settled THEN receipt.observed
                       ELSE greatest(receipt.reserved,receipt.observed) END;
    receipt.observed := greatest(receipt.observed,n);
    receipt.settled := receipt.settled OR (p->>'final')::boolean;
    new_charge := CASE WHEN receipt.settled THEN receipt.observed
                       ELSE greatest(receipt.reserved,receipt.observed) END;
    UPDATE quota_receipts SET observed=receipt.observed,settled=receipt.settled
      WHERE tenant_id=t AND owner_id=u AND request_key=k;
    UPDATE quota_days SET tokens=tokens+(new_charge-old_charge)
      WHERE tenant_id=t AND day_utc=receipt.day_utc;
    RETURN jsonb_build_object('settled',receipt.settled,'tokens',receipt.observed);
  END IF;
  IF FOUND THEN
    IF receipt.reserved<>n OR receipt.kind<>p->>'kind' THEN
      RETURN '{"error":"conflict"}';
    END IF;
    -- A replay is never permission to run an external effect twice.
    RETURN '{"admitted":false,"duplicate":true}';
  END IF;

  -- Incrementally retire owner-linked receipts after seven complete UTC
  -- days. An idle tenant is also covered by the privacy maintenance job.
  DELETE FROM quota_receipts WHERE ctid IN (
    SELECT ctid FROM quota_receipts WHERE tenant_id=t AND day_utc<today-7
      ORDER BY day_utc LIMIT 16
  );
  DELETE FROM quota_days WHERE ctid IN (
    SELECT d.ctid FROM quota_days d WHERE d.tenant_id=t AND d.day_utc<today-7
      AND NOT EXISTS (SELECT 1 FROM quota_receipts r
        WHERE r.tenant_id=t AND r.day_utc=d.day_utc)
      ORDER BY d.day_utc LIMIT 16
  );
  INSERT INTO quota_days(tenant_id,day_utc) VALUES(t,today) ON CONFLICT DO NOTHING;
  UPDATE quota_days SET calls=calls+1,tokens=tokens+n
    WHERE tenant_id=t AND day_utc=today AND calls<limits.max_calls
      AND tokens+n<=limits.max_tokens;
  IF NOT FOUND THEN RETURN '{"admitted":false}'; END IF;
  INSERT INTO quota_receipts(tenant_id,owner_id,request_key,day_utc,kind,reserved,settled)
    VALUES(t,u,k,today,p->>'kind',n,n=0);
  RETURN '{"admitted":true}';
EXCEPTION WHEN data_exception THEN RETURN invalid;
END
$$;
REVOKE ALL ON FUNCTION public.quota_command(uuid,uuid,text,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.quota_command(uuid,uuid,text,jsonb) TO productivity_app;
