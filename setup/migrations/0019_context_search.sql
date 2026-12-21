-- Context retrieval never promotes note text into approved memory. Keep the
-- lexical branch independent of the embedding service and pgvector operator.
CREATE INDEX notes_context_owner ON notes(tenant_id,created_by_subject_id);
CREATE FUNCTION context_terms(title text, tags text, content text) RETURNS tsvector
LANGUAGE sql IMMUTABLE STRICT SET search_path=pg_catalog,public,pg_temp AS $$
  SELECT setweight(to_tsvector('simple',left(title,1024)),'A') ||
         setweight(to_tsvector('simple',left(tags,1024)),'B') ||
         setweight(to_tsvector('simple',left(content,65536)),'D')
$$;
REVOKE ALL ON FUNCTION context_terms(text,text,text) FROM PUBLIC;
-- The expression index is maintained by the notes writer as well as the owner.
GRANT EXECUTE ON FUNCTION context_terms(text,text,text) TO productivity_app;
CREATE INDEX notes_context_lexical ON notes USING gin(context_terms(title,tags,content));

CREATE FUNCTION context_similarity(a vector,b vector) RETURNS double precision
LANGUAGE plpgsql IMMUTABLE STRICT SET search_path=pg_catalog,public,pg_temp AS $$
BEGIN
  RETURN 1-(a <=> b);
END
$$;
REVOKE ALL ON FUNCTION context_similarity(vector,vector) FROM PUBLIC;

CREATE FUNCTION context_command(t uuid,u uuid,op text,p jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE
  phrase text := btrim(p->>'query');
  terms tsquery;
  lim integer;
  probe vector;
  result jsonb;
  invalid CONSTANT jsonb := '{"error":"invalid"}';
BEGIN
  IF COALESCE(runtime_role(t,u),'') NOT IN ('owner','admin','member') THEN
    RETURN '{"error":"forbidden"}';
  END IF;
  IF op IS DISTINCT FROM 'context_search' OR jsonb_typeof(p) IS DISTINCT FROM 'object'
    OR p-ARRAY['query','limit','semantic']<>'{}'::jsonb
    OR jsonb_typeof(p->'query') IS DISTINCT FROM 'string'
    OR length(p->>'query') NOT BETWEEN 1 AND 256 OR phrase !~ '[^[:space:]]'
    OR jsonb_typeof(p->'limit') IS DISTINCT FROM 'number' OR p->>'limit' !~ '^([1-9]|10)$'
    OR jsonb_typeof(p->'semantic') IS DISTINCT FROM 'boolean' THEN RETURN invalid;
  END IF;
  lim:=(p->>'limit')::int;
  terms:=plainto_tsquery('simple',phrase);
  IF (p->>'semantic')::boolean AND EXISTS(
      SELECT 1 FROM notes WHERE tenant_id=t AND created_by_subject_id=u AND embedding IS NOT NULL
  ) THEN
    -- A single query embedding, even when many notes match.
    probe:=google_ml.embedding('__EMBEDDING_MODEL__',phrase)::vector;
  END IF;
  WITH candidates AS MATERIALIZED (
    SELECT n.id,n.created_at,ts_rank_cd(context_terms(n.title,n.tags,n.content),terms,32) AS lexical,
      context_similarity(n.embedding,probe) AS similarity
    FROM notes n WHERE n.tenant_id=t AND n.created_by_subject_id=u
      AND (context_terms(n.title,n.tags,n.content) @@ terms
        OR (probe IS NOT NULL AND n.embedding IS NOT NULL))
  ), ranked AS (
    SELECT id,created_at,
      CASE WHEN similarity BETWEEN 0.70 AND 1 THEN
        CASE WHEN lexical>0 THEN 'hybrid' ELSE 'semantic' END ELSE 'lexical' END AS source,
      CASE WHEN similarity BETWEEN 0.70 AND 1 THEN
        similarity+(1-similarity)*lexical ELSE lexical END AS score
    FROM candidates WHERE lexical>0 OR similarity BETWEEN 0.70 AND 1
    ORDER BY score DESC,created_at DESC,id DESC LIMIT lim
  )
  SELECT COALESCE(jsonb_agg(jsonb_build_object(
      'note_id',n.id,'title',left(n.title,180),'excerpt',left(n.content,300),
      'score',r.score,'source',r.source,'created_at',r.created_at)
      ORDER BY r.score DESC,r.created_at DESC,n.id DESC),'[]'::jsonb)
    INTO result FROM ranked r JOIN notes n ON n.id=r.id
    WHERE n.tenant_id=t AND n.created_by_subject_id=u;
  RETURN jsonb_build_object('matches',result);
END
$$;
REVOKE ALL ON FUNCTION context_command(uuid,uuid,text,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION context_command(uuid,uuid,text,jsonb) TO productivity_app;
