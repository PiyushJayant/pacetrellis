-- Watches are opt-in per owner and source. Only safe facts from our own
-- normalized activity ledger enter the inbox, never titles or instructions.
CREATE TABLE watch_subscriptions (
  tenant_id uuid NOT NULL, owner_id uuid NOT NULL,
  source text NOT NULL CHECK (source IN ('task','calendar')),
  zone text NOT NULL, quiet_start time, quiet_end time, muted boolean NOT NULL,
  PRIMARY KEY (tenant_id,owner_id,source),
  FOREIGN KEY (tenant_id,owner_id) REFERENCES tenant_memberships ON DELETE CASCADE,
  CHECK ((quiet_start IS NULL AND quiet_end IS NULL) OR
         (quiet_start IS NOT NULL AND quiet_end IS NOT NULL AND quiet_start<>quiet_end))
);
CREATE TABLE watch_inbox (
  event_id bigint PRIMARY KEY REFERENCES activity_events(id) ON DELETE CASCADE,
  tenant_id uuid NOT NULL, owner_id uuid NOT NULL, source text NOT NULL,
  entity_id bigint NOT NULL,
  kind text NOT NULL CHECK (kind IN ('task_completed','event_scheduled','event_deleted')),
  received_at timestamptz NOT NULL DEFAULT clock_timestamp(), delivered_at timestamptz,
  FOREIGN KEY (tenant_id,owner_id,source) REFERENCES watch_subscriptions ON DELETE CASCADE
);
CREATE INDEX watch_expiry ON watch_inbox(received_at);
CREATE INDEX watch_pending ON watch_inbox(event_id) WHERE delivered_at IS NULL;
CREATE INDEX watch_owner ON watch_inbox(tenant_id,owner_id,delivered_at DESC);
REVOKE ALL ON watch_subscriptions,watch_inbox FROM PUBLIC,productivity_app;

CREATE FUNCTION watch_record() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,public,pg_temp AS $$
BEGIN
  INSERT INTO watch_inbox(event_id,tenant_id,owner_id,source,entity_id,kind)
    SELECT NEW.id,w.tenant_id,w.owner_id,w.source,NEW.entity_id,NEW.event_type
    FROM watch_subscriptions w
    WHERE w.tenant_id=NEW.tenant_id AND w.owner_id=NEW.subject_id AND NOT w.muted
      AND w.source=CASE NEW.entity_type WHEN 'task' THEN 'task' ELSE 'calendar' END
      AND tenant_actor_role(w.tenant_id,w.owner_id) IN ('member','owner','admin')
    FOR SHARE OF w
    ON CONFLICT DO NOTHING;
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION watch_record() FROM PUBLIC;
CREATE TRIGGER watch_record_activity AFTER INSERT ON activity_events
FOR EACH ROW WHEN (NOT NEW.is_synthetic AND
  NEW.event_type IN ('task_completed','event_scheduled','event_deleted'))
EXECUTE FUNCTION watch_record();

CREATE FUNCTION watch_deauthorize() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,public,pg_temp AS $$
BEGIN
  DELETE FROM watch_subscriptions WHERE tenant_id=NEW.tenant_id AND owner_id=NEW.subject_id;
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION watch_deauthorize() FROM PUBLIC;
CREATE TRIGGER watch_clear_on_revocation AFTER UPDATE OF role,status ON tenant_memberships
FOR EACH ROW WHEN (NEW.role='viewer' OR NEW.status<>'active') EXECUTE FUNCTION watch_deauthorize();

-- Scanner-only. Leave quiet entries pending. A busy quiet source cannot
-- occupy the delivery limit and starve eligible users elsewhere.
CREATE FUNCTION process_watches(lim integer) RETURNS integer LANGUAGE plpgsql
SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE n integer; cutoff timestamptz := statement_timestamp()-interval '30 days';
BEGIN
  IF lim IS NULL OR lim NOT BETWEEN 1 AND 100 THEN RAISE invalid_parameter_value; END IF;
  DELETE FROM watch_inbox WHERE event_id IN (
    SELECT event_id FROM watch_inbox WHERE received_at<cutoff
      ORDER BY received_at LIMIT lim FOR UPDATE SKIP LOCKED
  );
  WITH eligible AS (
    SELECT i.event_id FROM watch_inbox i
      JOIN watch_subscriptions w USING(tenant_id,owner_id,source)
      CROSS JOIN LATERAL (SELECT (statement_timestamp() AT TIME ZONE w.zone)::time AS local_now) x
    WHERE i.received_at>=cutoff AND i.delivered_at IS NULL AND NOT w.muted
      AND tenant_actor_role(w.tenant_id,w.owner_id) IN ('member','owner','admin')
      AND (w.quiet_start IS NULL OR CASE WHEN w.quiet_start<w.quiet_end
        THEN x.local_now<w.quiet_start OR x.local_now>=w.quiet_end
        ELSE x.local_now>=w.quiet_end AND x.local_now<w.quiet_start END)
    ORDER BY i.event_id LIMIT lim FOR UPDATE OF i SKIP LOCKED
  )
  UPDATE watch_inbox i SET delivered_at=clock_timestamp() FROM eligible e
    WHERE i.event_id=e.event_id;
  GET DIAGNOSTICS n = ROW_COUNT;
  RETURN n;
END
$$;
REVOKE ALL ON FUNCTION process_watches(integer) FROM PUBLIC;

CREATE FUNCTION watch_command(t uuid,u uuid,op text,p jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE src text := p->>'source'; result jsonb; invalid CONSTANT jsonb := '{"error":"invalid"}';
BEGIN
  IF COALESCE(runtime_role(t,u),'') NOT IN ('owner','member','admin') THEN
    RETURN '{"error":"forbidden"}';
  END IF;
  IF jsonb_typeof(p) IS DISTINCT FROM 'object' THEN RETURN invalid; END IF;
  IF op='watch_inbox' AND p='{}'::jsonb THEN
    SELECT jsonb_agg(to_jsonb(n) ORDER BY n.delivered_at DESC,n.event_id DESC)
      INTO result FROM (
        SELECT event_id,kind,source,entity_id,received_at,delivered_at FROM watch_inbox
        WHERE tenant_id=t AND owner_id=u AND delivered_at IS NOT NULL
          AND received_at>=statement_timestamp()-interval '30 days'
        ORDER BY delivered_at DESC,event_id DESC LIMIT 50
      ) n;
    RETURN jsonb_build_object('notifications',COALESCE(result,'[]'));
  ELSIF op='watch_put' AND src IN ('task','calendar') THEN
    IF p->>'confirmation' IS DISTINCT FROM 'SUBSCRIBE'
       OR p-ARRAY['source','timezone','quiet_start','quiet_end','muted','confirmation']<>'{}'::jsonb
       OR jsonb_typeof(p->'muted') IS DISTINCT FROM 'boolean'
       OR p->>'quiet_start' !~ '^([01][0-9]|2[0-3]):[0-5][0-9]$'
       OR p->>'quiet_end' !~ '^([01][0-9]|2[0-3]):[0-5][0-9]$'
       OR NOT EXISTS(SELECT 1 FROM pg_timezone_names WHERE name=p->>'timezone')
      THEN RETURN invalid; END IF;
    INSERT INTO watch_subscriptions(tenant_id,owner_id,source,zone,quiet_start,quiet_end,muted)
      VALUES(t,u,src,p->>'timezone',(p->>'quiet_start')::time,(p->>'quiet_end')::time,
             (p->>'muted')::boolean)
      ON CONFLICT (tenant_id,owner_id,source) DO UPDATE SET
        zone=excluded.zone,quiet_start=excluded.quiet_start,
        quiet_end=excluded.quiet_end,muted=excluded.muted;
    IF (p->>'muted')::boolean THEN
      DELETE FROM watch_inbox WHERE tenant_id=t AND owner_id=u AND source=src
        AND delivered_at IS NULL;
    END IF;
  ELSIF op='watch_delete' AND src IN ('task','calendar') AND p-'source'='{}'::jsonb THEN
    DELETE FROM watch_subscriptions WHERE tenant_id=t AND owner_id=u AND source=src;
  ELSIF op IS DISTINCT FROM 'watch_list' OR p<>'{}'::jsonb THEN RETURN invalid;
  END IF;
  SELECT jsonb_agg(jsonb_build_object('source',source,'timezone',zone,'muted',muted,
      'quiet_start',to_char(quiet_start,'HH24:MI'),'quiet_end',to_char(quiet_end,'HH24:MI'))
      ORDER BY source) INTO result FROM watch_subscriptions WHERE tenant_id=t AND owner_id=u;
  RETURN jsonb_build_object('subscriptions',COALESCE(result,'[]'));
EXCEPTION WHEN data_exception OR check_violation THEN RETURN invalid;
END
$$;
REVOKE ALL ON FUNCTION watch_command(uuid,uuid,text,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION watch_command(uuid,uuid,text,jsonb) TO productivity_app;
