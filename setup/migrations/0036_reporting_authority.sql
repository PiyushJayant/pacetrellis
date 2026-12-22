-- Reuse the non-locking membership policy. Do not disclose raw identities
-- or grant the reporting reader access to role names or mutation functions.
CREATE FUNCTION public.reporting_actor_active(t uuid, u uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
  SELECT public.tenant_actor_role(t,u) IS NOT NULL
$$;
REVOKE ALL ON FUNCTION public.reporting_actor_active(uuid,uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.reporting_actor_active(uuid,uuid) TO productivity_analytics;
