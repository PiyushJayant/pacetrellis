-- Preserve existing Toolbox signatures and EXECUTE grants. All membership
-- writers, including the privacy worker, must take the same tenant lock
-- before reading roles. A missing role must never satisfy an admin check.
CREATE OR REPLACE FUNCTION public.guard_membership_change(
  p_tenant_id UUID, p_actor UUID, p_target UUID, p_action TEXT, p_role TEXT
)
RETURNS TEXT
LANGUAGE plpgsql
SET search_path = pg_catalog, public, pg_temp
AS $$
DECLARE
  actor_role TEXT;
  target_role TEXT;
  target_status TEXT;
BEGIN
  IF p_action IS NULL OR p_action NOT IN ('provision', 'update', 'revoke', 'erase')
     OR p_actor IS NULL OR p_target IS NULL THEN
    RAISE EXCEPTION 'invalid membership change' USING ERRCODE = '22023';
  END IF;

  PERFORM 1 FROM tenants WHERE id = p_tenant_id AND status = 'active'
    FOR NO KEY UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'tenant operation is not authorized' USING ERRCODE = '42501';
  END IF;
  -- Subjects are shared across tenants. Serialize provisioning, disablement
  -- and last-membership erasure in a consistent order across those tenants.
  PERFORM 1 FROM subjects WHERE id IN (p_actor, p_target)
    ORDER BY id FOR NO KEY UPDATE;
  SELECT m.role INTO actor_role
    FROM tenant_memberships m JOIN subjects s ON s.id = m.subject_id
    WHERE m.tenant_id = p_tenant_id AND m.subject_id = p_actor
      AND m.status = 'active' AND s.disabled_at IS NULL FOR SHARE OF m;
  IF actor_role IS NULL OR (
      actor_role NOT IN ('owner', 'admin')
      AND NOT (p_action = 'erase' AND p_actor = p_target)
  ) THEN
    RAISE EXCEPTION 'tenant operation is not authorized' USING ERRCODE = '42501';
  END IF;

  SELECT m.role, m.status INTO target_role, target_status
    FROM tenant_memberships m
    WHERE m.tenant_id = p_tenant_id AND m.subject_id = p_target FOR UPDATE;
  -- The actor must always be active. A privileged erasure request can
  -- target an existing revoked membership without ever restoring its access.
  IF p_action <> 'provision' AND target_status IS DISTINCT FROM 'active'
      AND NOT (p_action = 'erase' AND target_status IS NOT DISTINCT FROM 'revoked') THEN
    RAISE EXCEPTION 'membership change is not authorized' USING ERRCODE = '42501';
  END IF;
  IF p_action IN ('provision', 'update') AND (
    p_role IS NULL OR p_role NOT IN ('owner', 'admin', 'member', 'viewer')
  ) THEN
    RAISE EXCEPTION 'unsupported tenant role' USING ERRCODE = '22023';
  END IF;
  IF actor_role = 'admin' AND (
    target_role IN ('owner', 'admin') OR p_role IN ('owner', 'admin')
  ) THEN
    RAISE EXCEPTION 'only an owner can modify privileged roles' USING ERRCODE = '42501';
  END IF;
  IF p_action NOT IN ('revoke', 'erase') AND EXISTS (
    SELECT 1 FROM subjects WHERE id = p_target AND disabled_at IS NOT NULL
  ) THEN
    RAISE EXCEPTION 'disabled subject is not authorized' USING ERRCODE = '42501';
  END IF;

  -- Lock a surviving owner as well. A concurrent change to that row at
  -- stricter isolation must cause a serialization failure, not a stale count.
  IF target_role = 'owner' AND target_status = 'active'
      AND p_role IS DISTINCT FROM 'owner' THEN
    PERFORM 1 FROM tenant_memberships m JOIN subjects s ON s.id = m.subject_id
      WHERE m.tenant_id = p_tenant_id AND m.subject_id <> p_target
        AND m.role = 'owner' AND m.status = 'active' AND s.disabled_at IS NULL
      ORDER BY m.subject_id LIMIT 1 FOR SHARE OF m, s;
    IF NOT FOUND THEN
      RAISE EXCEPTION 'the last tenant owner cannot be removed' USING ERRCODE = '23514';
    END IF;
  END IF;
  RETURN target_role;
END
$$;
REVOKE ALL ON FUNCTION public.guard_membership_change(UUID, UUID, UUID, TEXT, TEXT)
  FROM PUBLIC;
