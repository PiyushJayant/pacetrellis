-- Remove at most one batch. Only rows actually deleted by this transaction
-- contribute to the rollup, so a concurrent erasure, retry or rollback cannot
-- double-count an event. The CDC export FK still cascades on every deletion.
CREATE OR REPLACE FUNCTION public.rollup_and_purge_activity(
  retention_days INTEGER, p_batch_size INTEGER
)
RETURNS BIGINT
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
SET timezone = 'UTC'
AS $$
DECLARE deleted_count BIGINT;
BEGIN
  IF retention_days IS NULL OR retention_days NOT BETWEEN 1 AND 3650
     OR p_batch_size IS NULL OR p_batch_size NOT BETWEEN 1 AND 10000 THEN
    RAISE EXCEPTION 'invalid retention bounds' USING ERRCODE = '22023';
  END IF;

  WITH expired AS (
    SELECT id FROM activity_events
    WHERE occurred_at < now() - make_interval(days => retention_days)
    ORDER BY occurred_at, id
    LIMIT p_batch_size FOR UPDATE SKIP LOCKED
  ), removed AS (
    DELETE FROM activity_events e USING expired
    WHERE e.id = expired.id
    RETURNING e.tenant_id, e.occurred_at::date AS activity_date,
      COALESCE(e.topic_id, 'uncategorized') AS topic_id, e.event_type, e.is_synthetic
  ), rollup AS (
    INSERT INTO daily_activity_aggregates AS totals(
      tenant_id, activity_date, topic_id, event_type, event_count
    )
    SELECT tenant_id, activity_date, topic_id, event_type, count(*)
    FROM removed WHERE NOT is_synthetic
    GROUP BY tenant_id, activity_date, topic_id, event_type
    -- Acquire aggregate locks in the same order across concurrent batches.
    ORDER BY tenant_id, activity_date, topic_id, event_type
    ON CONFLICT (tenant_id, activity_date, topic_id, event_type)
    DO UPDATE SET event_count = totals.event_count + EXCLUDED.event_count
  )
  SELECT count(*) INTO deleted_count FROM removed;
  RETURN deleted_count;
END
$$;

-- A rolling upgrade may still have an old job calling the one-argument API.
CREATE OR REPLACE FUNCTION public.rollup_and_purge_activity(retention_days INTEGER)
RETURNS BIGINT
LANGUAGE sql SECURITY INVOKER
SET search_path = pg_catalog, public, pg_temp
AS $$
  SELECT public.rollup_and_purge_activity(retention_days, 1000)
$$;

-- Do not export expired records left behind by the purge budget or row locks.
CREATE OR REPLACE FUNCTION public.list_pending_analytics_export(
  p_batch_size INTEGER, retention_days INTEGER
)
RETURNS TABLE(event_id BIGINT, tenant_id UUID, subject_id UUID)
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
SET timezone = 'UTC'
AS $$
BEGIN
  IF retention_days IS NULL OR retention_days NOT BETWEEN 1 AND 3650
     OR p_batch_size IS NULL OR p_batch_size NOT BETWEEN 1 AND 10000 THEN
    RAISE EXCEPTION 'invalid export bounds' USING ERRCODE = '22023';
  END IF;
  RETURN QUERY
    SELECT e.id, e.tenant_id, e.subject_id FROM activity_events e
    LEFT JOIN analytics_export_events x ON x.event_id = e.id
    WHERE e.occurred_at >= now() - make_interval(days => retention_days)
      AND (e.tenant_token IS NULL OR e.subject_token IS NULL OR x.event_id IS NULL)
    ORDER BY e.id
    LIMIT p_batch_size FOR UPDATE OF e SKIP LOCKED;
END
$$;

REVOKE ALL ON FUNCTION public.rollup_and_purge_activity(INTEGER),
  public.rollup_and_purge_activity(INTEGER, INTEGER),
  public.list_pending_analytics_export(INTEGER, INTEGER) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.rollup_and_purge_activity(INTEGER),
  public.rollup_and_purge_activity(INTEGER, INTEGER),
  public.list_pending_analytics_export(INTEGER, INTEGER) TO productivity_privacy;
