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
  IF p_action <> 'provision' AND target_status IS DISTINCT FROM 'active' THEN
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
  IF p_action <> 'revoke' AND EXISTS (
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

CREATE OR REPLACE FUNCTION public.list_tenant_members(
  p_tenant_id UUID, p_actor_subject_id UUID
)
RETURNS TABLE(
  subject_id UUID, external_subject TEXT, role TEXT, status TEXT,
  created_at TIMESTAMPTZ, updated_at TIMESTAMPTZ
)
LANGUAGE plpgsql STABLE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
BEGIN
  IF (tenant_actor_role(p_tenant_id, p_actor_subject_id) IN ('owner', 'admin'))
     IS NOT TRUE THEN
    RAISE EXCEPTION 'tenant administration is not authorized' USING ERRCODE = '42501';
  END IF;
  RETURN QUERY
    SELECT m.subject_id, s.external_subject, m.role, m.status, m.created_at, m.updated_at
    FROM tenant_memberships m JOIN subjects s ON s.id = m.subject_id
    WHERE m.tenant_id = p_tenant_id ORDER BY m.created_at, m.subject_id;
END
$$;

CREATE OR REPLACE FUNCTION public.provision_tenant_member(
  p_tenant_id UUID, p_actor_subject_id UUID, p_target_subject_id UUID,
  p_issuer TEXT, p_external_subject TEXT, p_role TEXT
)
RETURNS TABLE(subject_id UUID, external_subject TEXT, role TEXT, status TEXT)
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
BEGIN
  PERFORM guard_membership_change(
    p_tenant_id, p_actor_subject_id, p_target_subject_id, 'provision', p_role
  );
  IF NULLIF(btrim(p_issuer), '') IS NULL OR NULLIF(btrim(p_external_subject), '') IS NULL THEN
    RAISE EXCEPTION 'external identity is required' USING ERRCODE = '22023';
  END IF;
  INSERT INTO subjects(id, issuer, external_subject)
    VALUES (p_target_subject_id, p_issuer, p_external_subject)
    ON CONFLICT DO NOTHING;
  PERFORM 1 FROM subjects s
    WHERE s.id = p_target_subject_id AND s.issuer = p_issuer
      AND s.external_subject = p_external_subject AND s.disabled_at IS NULL FOR SHARE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'subject identity does not match its deterministic ID'
      USING ERRCODE = '23514';
  END IF;
  INSERT INTO tenant_memberships(tenant_id, subject_id, role, status)
    VALUES (p_tenant_id, p_target_subject_id, p_role, 'active')
    ON CONFLICT ON CONSTRAINT tenant_memberships_pkey DO UPDATE
      SET role = EXCLUDED.role, status = 'active', revoked_at = NULL, updated_at = now();
  RETURN QUERY SELECT p_target_subject_id, p_external_subject, p_role, 'active'::TEXT;
END
$$;

CREATE OR REPLACE FUNCTION public.update_tenant_member_role(
  p_tenant_id UUID, p_actor_subject_id UUID, p_target_subject_id UUID, p_role TEXT
)
RETURNS TABLE(subject_id UUID, role TEXT, status TEXT)
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
BEGIN
  PERFORM guard_membership_change(
    p_tenant_id, p_actor_subject_id, p_target_subject_id, 'update', p_role
  );
  UPDATE tenant_memberships m SET role = p_role, updated_at = now()
    WHERE m.tenant_id = p_tenant_id AND m.subject_id = p_target_subject_id;
  RETURN QUERY SELECT p_target_subject_id, p_role, 'active'::TEXT;
END
$$;

CREATE OR REPLACE FUNCTION public.revoke_tenant_member(
  p_tenant_id UUID, p_actor_subject_id UUID, p_target_subject_id UUID
)
RETURNS TABLE(subject_id UUID, role TEXT, status TEXT)
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
DECLARE target_role TEXT;
BEGIN
  target_role := guard_membership_change(
    p_tenant_id, p_actor_subject_id, p_target_subject_id, 'revoke', NULL
  );
  UPDATE tenant_memberships m SET status = 'revoked', revoked_at = now(), updated_at = now()
    WHERE m.tenant_id = p_tenant_id AND m.subject_id = p_target_subject_id;
  RETURN QUERY SELECT p_target_subject_id, target_role, 'revoked'::TEXT;
END
$$;

CREATE OR REPLACE FUNCTION public.request_subject_erasure(
  p_tenant_id UUID, p_actor_subject_id UUID, p_target_subject_id UUID
)
RETURNS TABLE(request_id UUID, subject_id UUID, status TEXT, requested_at TIMESTAMPTZ)
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
DECLARE existing_id UUID;
BEGIN
  PERFORM guard_membership_change(
    p_tenant_id, p_actor_subject_id, p_target_subject_id, 'erase', NULL
  );
  SELECT r.id INTO existing_id FROM privacy_erasure_requests r
    WHERE r.tenant_id = p_tenant_id AND r.subject_id = p_target_subject_id
      AND r.status IN ('pending', 'processing') FOR UPDATE;
  IF existing_id IS NULL THEN
    INSERT INTO privacy_erasure_requests(tenant_id, subject_id, requested_by_subject_id)
      VALUES (p_tenant_id, p_target_subject_id, p_actor_subject_id)
      RETURNING id INTO existing_id;
  END IF;
  RETURN QUERY SELECT r.id, r.subject_id, r.status, r.requested_at
    FROM privacy_erasure_requests r WHERE r.id = existing_id;
END
$$;

CREATE OR REPLACE FUNCTION public.erase_subject_data(request_uuid UUID)
RETURNS VOID
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
DECLARE request_row privacy_erasure_requests%ROWTYPE;
BEGIN
  -- Read identifiers first. Always acquire the tenant lock before the
  -- request lock, in the same order as request_subject_erasure.
  SELECT * INTO request_row FROM privacy_erasure_requests WHERE id = request_uuid;
  IF NOT FOUND OR request_row.status NOT IN ('pending', 'failed') THEN
    RAISE EXCEPTION 'invalid erasure request state' USING ERRCODE = '22023';
  END IF;
  PERFORM guard_membership_change(
    request_row.tenant_id, request_row.requested_by_subject_id,
    request_row.subject_id, 'erase', NULL
  );
  UPDATE privacy_erasure_requests
    SET status = 'processing', failure_code = NULL, attempts = attempts + 1, updated_at = now()
    WHERE id = request_uuid AND status IN ('pending', 'failed')
      AND tenant_id = request_row.tenant_id AND subject_id = request_row.subject_id
      AND requested_by_subject_id = request_row.requested_by_subject_id;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'invalid erasure request state' USING ERRCODE = '22023';
  END IF;
  DELETE FROM tasks WHERE tenant_id = request_row.tenant_id
    AND created_by_subject_id = request_row.subject_id;
  DELETE FROM notes WHERE tenant_id = request_row.tenant_id
    AND created_by_subject_id = request_row.subject_id;
  DELETE FROM events WHERE tenant_id = request_row.tenant_id
    AND created_by_subject_id = request_row.subject_id;
  DELETE FROM activity_events WHERE tenant_id = request_row.tenant_id
    AND subject_id = request_row.subject_id;
  DELETE FROM tenant_memberships WHERE tenant_id = request_row.tenant_id
    AND subject_id = request_row.subject_id;
  IF NOT EXISTS (SELECT 1 FROM tenant_memberships WHERE subject_id = request_row.subject_id) THEN
    UPDATE subjects SET issuer = 'urn:productivity-intelligence:erased',
      external_subject = 'erased:' || request_uuid::text, disabled_at = now()
      WHERE id = request_row.subject_id;
  END IF;
  UPDATE privacy_erasure_requests SET status = 'completed', completed_at = now(),
    updated_at = now() WHERE id = request_uuid;
END
$$;
