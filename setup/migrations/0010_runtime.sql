-- Only the private application role can invoke fixed operations. All account
-- state, including ADK app: and user: keys, belongs to one membership.
CREATE SEQUENCE runtime_revision;
CREATE TABLE chat_sessions (
  tenant_id uuid NOT NULL, owner_id uuid NOT NULL, session_id text NOT NULL,
  version bigint NOT NULL DEFAULT nextval('runtime_revision'),
  state jsonb NOT NULL DEFAULT '{}',
  updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  PRIMARY KEY (tenant_id,owner_id,session_id),
  FOREIGN KEY (tenant_id,owner_id) REFERENCES tenant_memberships ON DELETE CASCADE,
  CHECK (session_id ~ '^[a-zA-Z0-9_-]{1,128}$'),
  CHECK (jsonb_typeof(state) = 'object' AND octet_length(state::text) <= 262144)
);
CREATE INDEX chat_sessions_expiry ON chat_sessions(updated_at);
CREATE TABLE chat_events (
  tenant_id uuid NOT NULL, owner_id uuid NOT NULL, session_id text NOT NULL,
  version bigint NOT NULL, event jsonb NOT NULL,
  PRIMARY KEY(tenant_id,owner_id,session_id,version),
  FOREIGN KEY (tenant_id,owner_id,session_id) REFERENCES chat_sessions ON DELETE CASCADE,
  CHECK (jsonb_typeof(event) = 'object' AND octet_length(event::text) <= 1048576)
);
CREATE UNIQUE INDEX chat_event_identity ON chat_events
  (tenant_id,owner_id,session_id,(event->>'id'));
CREATE TABLE chat_state (
  tenant_id uuid NOT NULL, owner_id uuid NOT NULL, state jsonb NOT NULL,
  updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  PRIMARY KEY (tenant_id,owner_id),
  FOREIGN KEY (tenant_id,owner_id) REFERENCES tenant_memberships ON DELETE CASCADE,
  CHECK (jsonb_typeof(state) = 'object' AND octet_length(state::text) <= 262144)
);
CREATE TABLE chat_artifacts (
  tenant_id uuid NOT NULL, owner_id uuid NOT NULL, scope text NOT NULL,
  session_ref text GENERATED ALWAYS AS (NULLIF(scope,'')) STORED,
  filename text NOT NULL, version bigint NOT NULL, part jsonb NOT NULL, metadata jsonb NOT NULL,
  created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  PRIMARY KEY (tenant_id,owner_id,scope,filename,version),
  FOREIGN KEY (tenant_id,owner_id) REFERENCES tenant_memberships ON DELETE CASCADE,
  FOREIGN KEY (tenant_id,owner_id,session_ref) REFERENCES chat_sessions ON DELETE CASCADE,
  CHECK ((scope = '') = (filename LIKE 'user:%')),
  CHECK (length(filename) BETWEEN 1 AND 255 AND octet_length(part::text) <= 532480
         AND octet_length(metadata::text) <= 16384)
);
CREATE INDEX chat_artifacts_expiry ON chat_artifacts(created_at);
REVOKE ALL ON chat_sessions, chat_state, chat_artifacts, chat_events FROM PUBLIC, productivity_app;
REVOKE ALL ON SEQUENCE runtime_revision FROM PUBLIC, productivity_app;

-- Hold authorization until commit, in the same order as the membership guard.
CREATE FUNCTION runtime_role(t uuid, u uuid) RETURNS text LANGUAGE plpgsql
SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE r text;
BEGIN
  PERFORM 1 FROM tenants WHERE id=t AND status='active' FOR SHARE;
  IF NOT FOUND THEN RETURN NULL; END IF;
  PERFORM 1 FROM subjects WHERE id=u AND disabled_at IS NULL FOR SHARE;
  IF NOT FOUND THEN RETURN NULL; END IF;
  SELECT role INTO r FROM tenant_memberships
    WHERE tenant_id=t AND subject_id=u AND status='active' FOR SHARE;
  RETURN r;
END
$$;
REVOKE ALL ON FUNCTION runtime_role(uuid,uuid) FROM PUBLIC;

CREATE FUNCTION runtime_command(t uuid,u uuid,op text,p jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
  sid text := p->>'session_id';
  fname text := p->>'filename';
  cutoff timestamptz := clock_timestamp() - interval '30 days';
  s chat_sessions%ROWTYPE;
  shared jsonb := '{}';
  shared_delta jsonb;
  local_delta jsonb;
  result jsonb;
  v bigint;
BEGIN
  IF runtime_role(t,u) IS NULL THEN RETURN '{"error":"forbidden"}'; END IF;
  IF jsonb_typeof(p) IS DISTINCT FROM 'object' OR p ?| ARRAY['tenant_id','owner_id','subject_id']
    THEN RETURN '{"error":"invalid"}'; END IF;
  -- Serialize per owner so app/user state and file versions cannot race.
  PERFORM pg_advisory_xact_lock(hashtextextended(t::text || u::text, 10));
  DELETE FROM chat_sessions WHERE tenant_id=t AND owner_id=u AND updated_at<cutoff;
  DELETE FROM chat_state WHERE tenant_id=t AND owner_id=u AND updated_at<cutoff;
  DELETE FROM chat_artifacts WHERE tenant_id=t AND owner_id=u AND created_at<cutoff;
  SELECT state INTO shared FROM chat_state WHERE tenant_id=t AND owner_id=u;
  shared := COALESCE(shared,'{}');
  IF op='session_list' THEN
    SELECT jsonb_agg(jsonb_build_object('session_id',session_id,'version',version,
      'updated_at',extract(epoch from updated_at),'state',state || shared)
      ORDER BY updated_at DESC,session_id) INTO result
      FROM chat_sessions WHERE tenant_id=t AND owner_id=u;
    RETURN jsonb_build_object('sessions',COALESCE(result,'[]'));
  END IF;
  SELECT * INTO s FROM chat_sessions WHERE tenant_id=t AND owner_id=u AND session_id=sid;
  IF op LIKE 'artifact_%' THEN
    IF sid IS NULL OR (sid<>'' AND s.session_id IS NULL) THEN
      IF op='artifact_save' THEN RETURN '{"error":"forbidden"}'; END IF;
      IF op='artifact_keys' THEN RETURN '{"keys":[]}'; END IF;
      IF op='artifact_versions' THEN RETURN '{"versions":[]}'; END IF;
      RETURN '{}';
    END IF;
    IF op='artifact_keys' THEN
      SELECT jsonb_agg(DISTINCT filename ORDER BY filename) INTO result
        FROM chat_artifacts WHERE tenant_id=t AND owner_id=u AND scope IN ('',sid);
      RETURN jsonb_build_object('keys',COALESCE(result,'[]'));
    END IF;
    IF op='artifact_delete' THEN
      DELETE FROM chat_artifacts WHERE tenant_id=t AND owner_id=u AND scope=sid AND filename=fname;
      RETURN '{}';
    END IF;
    IF op='artifact_save' THEN
      SELECT COALESCE(max(version)+1,0) INTO v FROM chat_artifacts
        WHERE tenant_id=t AND owner_id=u AND scope=sid AND filename=fname;
      INSERT INTO chat_artifacts(tenant_id,owner_id,scope,filename,version,part,metadata)
        VALUES(t,u,sid,fname,v,p->'part',COALESCE(p->'metadata','{}'));
      RETURN jsonb_build_object('version',v);
    END IF;
    IF op='artifact_versions' THEN
      SELECT jsonb_agg(jsonb_build_object('version',version,'metadata',metadata,
        'mime_type',COALESCE(part#>>'{inline_data,mime_type}','text/plain'),
        'created_at',extract(epoch from created_at)) ORDER BY version) INTO result
        FROM chat_artifacts WHERE tenant_id=t AND owner_id=u AND scope=sid AND filename=fname;
      RETURN jsonb_build_object('versions',COALESCE(result,'[]'));
    END IF;
    IF op='artifact_load' THEN
      SELECT jsonb_build_object('part',part,'metadata',metadata,'version',version,
        'created_at',extract(epoch from created_at)) INTO result FROM chat_artifacts
        WHERE tenant_id=t AND owner_id=u AND scope=sid AND filename=fname
          AND (p->>'version' IS NULL OR version=(p->>'version')::bigint)
        ORDER BY version DESC LIMIT 1;
      RETURN COALESCE(result,'{}');
    END IF;
    RETURN '{"error":"invalid"}';
  END IF;
  IF op='session_delete' THEN
    DELETE FROM chat_sessions WHERE tenant_id=t AND owner_id=u AND session_id=sid;
    RETURN '{}';
  END IF;
  IF op IN ('session_create','session_append') THEN
    IF op='session_create' THEN
      IF s.session_id IS NOT NULL THEN RETURN '{"conflict":true}'; END IF;
      INSERT INTO chat_sessions(tenant_id,owner_id,session_id) VALUES(t,u,sid) RETURNING * INTO s;
    ELSIF s.session_id IS NULL OR s.version IS DISTINCT FROM (p->>'version')::bigint THEN
      RETURN '{"conflict":true}';
    END IF;
    SELECT jsonb_object_agg(key,value) FILTER (WHERE key ~ '^(user|app):'),
           jsonb_object_agg(key,value) FILTER (WHERE key !~ '^(user|app|temp):')
      INTO shared_delta,local_delta FROM jsonb_each(COALESCE(p->'state','{}'));
    IF shared_delta IS NOT NULL THEN
      shared := shared || shared_delta;
      INSERT INTO chat_state(tenant_id,owner_id,state) VALUES(t,u,shared)
        ON CONFLICT (tenant_id,owner_id) DO UPDATE SET state=excluded.state,
        updated_at=clock_timestamp();
    END IF;
    UPDATE chat_sessions SET state=state || COALESCE(local_delta,'{}'),
      version=nextval('runtime_revision'),updated_at=clock_timestamp()
      WHERE tenant_id=t AND owner_id=u AND session_id=sid RETURNING * INTO s;
    IF op='session_append' THEN
      INSERT INTO chat_events VALUES(t,u,sid,s.version,p->'event');
    END IF;
  ELSIF op IS DISTINCT FROM 'session_get' THEN RETURN '{"error":"invalid"}';
  END IF;
  IF s.session_id IS NULL THEN RETURN '{}'; END IF;
  result := jsonb_build_object('session_id',sid,'version',s.version,
    'state',s.state || shared,'updated_at',extract(epoch from s.updated_at));
  IF op='session_append' THEN RETURN result; END IF;
  RETURN result || jsonb_build_object('events',COALESCE((
    SELECT jsonb_agg(event ORDER BY version) FROM chat_events
    WHERE tenant_id=t AND owner_id=u AND session_id=sid),'[]'::jsonb));
EXCEPTION WHEN unique_violation THEN RETURN '{"conflict":true}';
END
$$;
REVOKE ALL ON FUNCTION runtime_command(uuid,uuid,text,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION runtime_command(uuid,uuid,text,jsonb) TO productivity_app;
