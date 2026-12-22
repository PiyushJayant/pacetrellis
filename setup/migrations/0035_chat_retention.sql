-- Only purge_expired_state batches chat cleanup. Owner requests and scans
-- must never cascade through arbitrarily long histories during expiry.
-- Pin the legacy session_page interval of 30 days to 720 elapsed hours.
ALTER FUNCTION public.runtime_command(uuid,uuid,text,jsonb) SET timezone TO 'UTC';

CREATE OR REPLACE FUNCTION public.runtime_storage_command(t uuid,u uuid,op text,p jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
  sid text := p->>'session_id';
  fname text := p->>'filename';
  cutoff timestamptz;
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
  cutoff := clock_timestamp() - interval '720 hours';
  SELECT state INTO shared FROM chat_state WHERE tenant_id=t AND owner_id=u AND updated_at>=cutoff;
  shared := COALESCE(shared,'{}');
  IF op='session_list' THEN
    SELECT jsonb_agg(jsonb_build_object('session_id',session_id,'version',version,
      'updated_at',extract(epoch from updated_at),'state',state || shared)
      ORDER BY updated_at DESC,session_id) INTO result
      FROM chat_sessions WHERE tenant_id=t AND owner_id=u AND updated_at>=cutoff;
    RETURN jsonb_build_object('sessions',COALESCE(result,'[]'));
  END IF;
  SELECT * INTO s FROM chat_sessions WHERE tenant_id=t AND owner_id=u AND session_id=sid FOR UPDATE;
  -- A recent artifact can outlive an inactive session. Permit reads and
  -- explicit removal during that interval, but never revive the parent.
  IF s.updated_at < cutoff THEN
    IF op='artifact_save' THEN RETURN '{"error":"forbidden"}'; END IF;
    IF op IN ('session_append','session_create') THEN RETURN '{"conflict":true}'; END IF;
    IF op='session_get' THEN RETURN '{}'; END IF;
  END IF;
  IF op LIKE 'artifact_%' THEN
    IF sid IS NULL OR (sid<>'' AND s.session_id IS NULL) THEN
      IF op='artifact_save' THEN RETURN '{"error":"forbidden"}'; END IF;
      IF op='artifact_keys' THEN RETURN '{"keys":[]}'; END IF;
      IF op='artifact_versions' THEN RETURN '{"versions":[]}'; END IF;
      RETURN '{}';
    END IF;
    IF op='artifact_keys' THEN
      SELECT jsonb_agg(DISTINCT filename ORDER BY filename) INTO result
        FROM chat_artifacts WHERE tenant_id=t AND owner_id=u AND scope IN ('',sid) AND created_at>=cutoff;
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
        FROM chat_artifacts WHERE tenant_id=t AND owner_id=u AND scope=sid AND filename=fname
          AND created_at>=cutoff;
      RETURN jsonb_build_object('versions',COALESCE(result,'[]'));
    END IF;
    IF op='artifact_load' THEN
      SELECT jsonb_build_object('part',part,'metadata',metadata,'version',version,
        'created_at',extract(epoch from created_at)) INTO result FROM chat_artifacts
        WHERE tenant_id=t AND owner_id=u AND scope=sid AND filename=fname
          AND created_at>=cutoff AND (p->>'version' IS NULL OR version=(p->>'version')::bigint)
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

CREATE OR REPLACE FUNCTION public.purge_runtime_records(lim integer) RETURNS void
LANGUAGE plpgsql SET search_path=pg_catalog,public,pg_temp AS $$
BEGIN
  DELETE FROM dispatch_jobs WHERE job_id IN (SELECT job_id FROM dispatch_jobs
    WHERE finished_at < now()-interval '30 days' ORDER BY finished_at LIMIT lim FOR UPDATE SKIP LOCKED);
  DELETE FROM task_goals WHERE goal_id IN (SELECT goal_id FROM task_goals
    WHERE state IN ('completed','cancelled','failed') AND updated_at < now()-interval '90 days'
    ORDER BY updated_at LIMIT lim FOR UPDATE SKIP LOCKED);
END
$$;
