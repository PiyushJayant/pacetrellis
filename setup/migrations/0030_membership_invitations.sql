-- Existing bootstrap members retain their original signed tenant and role.
-- New grants and authority changes require fresh provider credentials.
ALTER TABLE public.tenant_memberships
  ADD COLUMN claim_id uuid,
  ADD COLUMN valid_since bigint NOT NULL DEFAULT 0;

CREATE TABLE public.membership_invitations (
  invitation_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  actor uuid NOT NULL,
  target uuid NOT NULL,
  role text NOT NULL CHECK (role IN ('owner','admin','member','viewer')),
  created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  expires_at timestamptz NOT NULL DEFAULT clock_timestamp() + interval '24 hours',
  UNIQUE(tenant_id, target),
  FOREIGN KEY (tenant_id,actor) REFERENCES tenant_memberships ON DELETE CASCADE
);
REVOKE ALL ON public.membership_invitations FROM PUBLIC, productivity_app;
CREATE INDEX membership_invitation_expiry ON public.membership_invitations(expires_at);

CREATE FUNCTION public.rotate_membership_claim() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    DELETE FROM membership_invitations
      WHERE tenant_id=OLD.tenant_id AND (target=OLD.subject_id OR actor=OLD.subject_id);
    RETURN OLD;
  END IF;
  IF TG_OP = 'INSERT' OR NEW.role IS DISTINCT FROM OLD.role
      OR NEW.status IS DISTINCT FROM OLD.status THEN
    NEW.claim_id := gen_random_uuid();
    NEW.valid_since := ceil(extract(epoch FROM clock_timestamp()));
    DELETE FROM membership_invitations
      WHERE tenant_id=NEW.tenant_id AND (target=NEW.subject_id OR actor=NEW.subject_id);
  END IF;
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION public.rotate_membership_claim() FROM PUBLIC;
CREATE TRIGGER membership_claim_rotation
  BEFORE INSERT OR DELETE OR UPDATE OF role,status ON public.tenant_memberships
  FOR EACH ROW EXECUTE FUNCTION public.rotate_membership_claim();

CREATE FUNCTION public.authorize_session(t uuid,u uuid,iss text,uid text)
RETURNS TABLE(role text,claim_id uuid,valid_since bigint)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
  SELECT a.role,m.claim_id,m.valid_since
    FROM authorize_identity(t,u,iss,uid) a
    JOIN tenant_memberships m ON m.tenant_id=t AND m.subject_id=u
$$;
REVOKE ALL ON FUNCTION public.authorize_session(uuid,uuid,text,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.authorize_session(uuid,uuid,text,text) TO productivity_app;

-- Never keep a database transaction open during identity-provider I/O.
-- Prepare returns a plan, accept repeats all checks after claim verification.
CREATE FUNCTION public.invitation_command(op text, p jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE
  t uuid := (p->>'tenant_id')::uuid;
  u uuid := (p->>'target')::uuid;
  a uuid := (p->>'actor')::uuid;
  k uuid := (p->>'invitation_id')::uuid;
  r text := p->>'role';
  pending membership_invitations%ROWTYPE;
BEGIN
  IF op = 'issue' THEN
    PERFORM guard_membership_change(t,a,u,'provision',r);
    IF EXISTS (SELECT FROM tenant_memberships WHERE tenant_id=t AND subject_id=u
        AND status='active') THEN
      RAISE EXCEPTION 'already active' USING ERRCODE='42501';
    END IF;
    DELETE FROM membership_invitations WHERE invitation_id IN (
      SELECT invitation_id FROM membership_invitations WHERE expires_at<=clock_timestamp()
        ORDER BY expires_at LIMIT 100 FOR UPDATE SKIP LOCKED
    );
    DELETE FROM membership_invitations WHERE tenant_id=t AND target=u;
    INSERT INTO membership_invitations(tenant_id,actor,target,role)
      VALUES(t,a,u,r) RETURNING * INTO pending;
    RETURN jsonb_build_object('invitation_id',pending.invitation_id,
      'expires_at',pending.expires_at,'role',pending.role);
  ELSIF op = 'cancel' THEN
    PERFORM 1 FROM tenants WHERE id=t FOR NO KEY UPDATE;
    DELETE FROM membership_invitations
      WHERE tenant_id=t AND invitation_id=k AND
        (tenant_actor_role(t,a)='owner' OR (actor=a AND tenant_actor_role(t,a)='admin'));
    IF NOT FOUND THEN
      RAISE EXCEPTION 'invalid invitation' USING ERRCODE='42501';
    END IF;
    RETURN '{"status":"cancelled"}';
  ELSIF op IN ('prepare','accept') THEN
    -- Lock the tenant before the invitation, as for revocation or reissuance.
    SELECT * INTO pending FROM membership_invitations WHERE invitation_id=k AND target=u;
    IF NOT FOUND THEN
      RAISE EXCEPTION 'invalid invitation' USING ERRCODE='42501';
    END IF;
    PERFORM guard_membership_change(
      pending.tenant_id,pending.actor,u,'provision',pending.role
    );
    PERFORM 1 FROM membership_invitations
      WHERE invitation_id=k AND target=u AND expires_at>clock_timestamp() FOR UPDATE;
    IF NOT FOUND OR EXISTS (SELECT FROM tenant_memberships
        WHERE tenant_id=pending.tenant_id AND subject_id=u AND status='active') THEN
      RAISE EXCEPTION 'invalid invitation' USING ERRCODE='42501';
    END IF;
    IF op='prepare' THEN
      RETURN jsonb_build_object('tenant_id',pending.tenant_id,'role',pending.role);
    END IF;
    IF pending.tenant_id IS DISTINCT FROM t OR pending.role IS DISTINCT FROM r
      OR COALESCE((p->>'authenticated_at')::bigint,0) < floor(extract(epoch FROM pending.created_at))
      OR (p->>'authenticated_at')::bigint >= extract(epoch FROM pending.expires_at) THEN
      RAISE EXCEPTION 'claim mismatch' USING ERRCODE='42501';
    END IF;
    -- The membership trigger consumes this invitation. Override its default
    -- rotation with the exact binding the provider has just signed.
    PERFORM provision_tenant_member(t,pending.actor,u,p->>'issuer',p->>'external_subject',r);
    UPDATE tenant_memberships SET claim_id=k,
      valid_since=(p->>'authenticated_at')::bigint
      WHERE tenant_id=t AND subject_id=u;
    RETURN '{"status":"active"}';
  END IF;
  RAISE EXCEPTION 'invalid invitation operation' USING ERRCODE='22023';
END
$$;
REVOKE ALL ON FUNCTION public.invitation_command(text,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.invitation_command(text,jsonb) TO productivity_app;
