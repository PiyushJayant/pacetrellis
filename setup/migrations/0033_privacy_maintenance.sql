-- Explicit re-confirmation can unblock an existing request after the original
-- requester lost access. The worker still checks the current authorizer using
-- guard_membership_change. No part of this operation reactivates a membership.
ALTER TABLE privacy_erasure_requests
  ADD COLUMN original_requester_id uuid,
  ADD COLUMN reconfirmed_at timestamptz;

CREATE OR REPLACE FUNCTION public.request_subject_erasure(
  p_tenant_id UUID, p_actor_subject_id UUID, p_target_subject_id UUID
)
RETURNS TABLE(request_id UUID, subject_id UUID, status TEXT, requested_at TIMESTAMPTZ)
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
  existing privacy_erasure_requests%ROWTYPE;
  target_role text;
  original_role text;
BEGIN
  target_role := guard_membership_change(
    p_tenant_id,p_actor_subject_id,p_target_subject_id,'erase',NULL
  );
  SELECT * INTO existing FROM privacy_erasure_requests r
    WHERE r.tenant_id=p_tenant_id AND r.subject_id=p_target_subject_id
      AND r.status IN ('pending','processing') FOR UPDATE;
  IF NOT FOUND THEN
    INSERT INTO privacy_erasure_requests(tenant_id,subject_id,requested_by_subject_id)
      VALUES(p_tenant_id,p_target_subject_id,p_actor_subject_id) RETURNING * INTO existing;
  ELSIF existing.status='pending' AND existing.requested_by_subject_id<>p_actor_subject_id THEN
    original_role := tenant_actor_role(p_tenant_id,existing.requested_by_subject_id);
    IF original_role IS NULL OR (
      existing.requested_by_subject_id<>p_target_subject_id AND
      (original_role NOT IN ('admin','owner') OR
        (original_role='admin' AND target_role IN ('admin','owner')))
    ) THEN
      UPDATE privacy_erasure_requests r
        SET original_requester_id=coalesce(r.original_requester_id,r.requested_by_subject_id),
            requested_by_subject_id=p_actor_subject_id,
            reconfirmed_at=clock_timestamp(),updated_at=clock_timestamp()
        WHERE r.id=existing.id;
    END IF;
  END IF;
  RETURN QUERY SELECT existing.id,existing.subject_id,existing.status,existing.requested_at;
END
$$;

-- Index by global expiry for maintenance of idle tenants. Existing per-owner
-- indexes serve interactive reads. No application role gains table access.
CREATE INDEX create_receipt_expiry ON create_receipts(created_at);
CREATE INDEX action_expiry_global ON action_approvals(expires_at);
CREATE INDEX booking_expiry_global ON calendar_bookings(expires_at);
CREATE INDEX quota_receipt_expiry_global ON quota_receipts(day_utc);
CREATE INDEX quota_day_expiry ON quota_days(day_utc);
CREATE INDEX chat_state_expiry ON chat_state(updated_at);
-- Match interactive cleanup in 0017 to 720 elapsed hours across DST.
ALTER FUNCTION public.action_command(uuid,uuid,text,jsonb) SET timezone='UTC';

CREATE FUNCTION public.purge_expired_state(batch_size integer) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,public,pg_temp SET timezone='UTC' AS $$
DECLARE
  cutoff timestamptz := now() - interval '720 hours';
  day_cutoff date := current_date - 7;
  removed integer;
  totals jsonb := '{}';
BEGIN
  IF batch_size IS NULL OR batch_size NOT BETWEEN 1 AND 10000 THEN
    RAISE invalid_parameter_value;
  END IF;
  -- Keep the entire retry window, including the exact boundary. The full
  -- ordered batch receipt expires as a unit. No source record is deleted.
  DELETE FROM create_receipts WHERE ctid IN (
    SELECT ctid FROM create_receipts WHERE created_at<cutoff
      ORDER BY created_at LIMIT batch_size FOR UPDATE SKIP LOCKED
  );
  GET DIAGNOSTICS removed = ROW_COUNT;
  totals := totals || jsonb_build_object('create_receipts',removed);
  DELETE FROM calendar_bookings WHERE ctid IN (
    SELECT ctid FROM calendar_bookings WHERE expires_at<cutoff
      ORDER BY expires_at LIMIT batch_size FOR UPDATE SKIP LOCKED
  );
  GET DIAGNOSTICS removed = ROW_COUNT;
  totals := totals || jsonb_build_object('calendar_bookings',removed);
  DELETE FROM action_approvals WHERE ctid IN (
    SELECT ctid FROM action_approvals WHERE expires_at<cutoff
      ORDER BY expires_at LIMIT batch_size FOR UPDATE SKIP LOCKED
  );
  GET DIAGNOSTICS removed = ROW_COUNT;
  totals := totals || jsonb_build_object('action_approvals',removed);
  DELETE FROM membership_invitations WHERE ctid IN (
    SELECT ctid FROM membership_invitations WHERE expires_at<=now()
      ORDER BY expires_at LIMIT batch_size FOR UPDATE SKIP LOCKED
  );
  GET DIAGNOSTICS removed = ROW_COUNT;
  totals := totals || jsonb_build_object('membership_invitations',removed);
  DELETE FROM quota_receipts WHERE ctid IN (
    SELECT ctid FROM quota_receipts WHERE day_utc<day_cutoff
      ORDER BY day_utc LIMIT batch_size FOR UPDATE SKIP LOCKED
  );
  GET DIAGNOSTICS removed = ROW_COUNT;
  totals := totals || jsonb_build_object('quota_receipts',removed);
  DELETE FROM quota_days WHERE ctid IN (
    SELECT d.ctid FROM quota_days d WHERE d.day_utc<day_cutoff
      AND NOT EXISTS (
        SELECT FROM quota_receipts r WHERE r.tenant_id=d.tenant_id AND r.day_utc=d.day_utc
      )
      ORDER BY d.day_utc LIMIT batch_size FOR UPDATE SKIP LOCKED
  );
  GET DIAGNOSTICS removed = ROW_COUNT;
  totals := totals || jsonb_build_object('quota_days',removed);
  DELETE FROM scoped_memories WHERE ctid IN (
    SELECT ctid FROM scoped_memories WHERE expires_at<=now()
      ORDER BY expires_at LIMIT batch_size FOR UPDATE SKIP LOCKED
  );
  GET DIAGNOSTICS removed = ROW_COUNT;
  totals := totals || jsonb_build_object('scoped_memories',removed);
  DELETE FROM watch_inbox WHERE ctid IN (
    SELECT ctid FROM watch_inbox WHERE received_at<cutoff
      ORDER BY received_at LIMIT batch_size FOR UPDATE SKIP LOCKED
  );
  GET DIAGNOSTICS removed = ROW_COUNT;
  totals := totals || jsonb_build_object('watch_inbox',removed);
  DELETE FROM chat_state WHERE ctid IN (
    SELECT ctid FROM chat_state WHERE updated_at<cutoff
      ORDER BY updated_at LIMIT batch_size FOR UPDATE SKIP LOCKED
  );
  GET DIAGNOSTICS removed = ROW_COUNT;
  totals := totals || jsonb_build_object('chat_state',removed);
  DELETE FROM chat_artifacts WHERE ctid IN (
    SELECT ctid FROM chat_artifacts WHERE created_at<cutoff
      ORDER BY created_at LIMIT batch_size FOR UPDATE SKIP LOCKED
  );
  GET DIAGNOSTICS removed = ROW_COUNT;
  totals := totals || jsonb_build_object('chat_artifacts',removed);

  -- Deleting a session outright can cascade into an unbounded history.
  -- Lock expired parents first, drain their events in pages and remove only
  -- empty parents. A live session or recently written artifact survives.
  WITH expired AS MATERIALIZED (
    SELECT s.tenant_id,s.owner_id,s.session_id FROM chat_sessions s
      WHERE s.updated_at<cutoff AND EXISTS (
        SELECT FROM chat_events e WHERE (e.tenant_id,e.owner_id,e.session_id)=
          (s.tenant_id,s.owner_id,s.session_id)
      )
      ORDER BY s.updated_at LIMIT batch_size FOR UPDATE SKIP LOCKED
  )
  DELETE FROM chat_events WHERE ctid IN (
    SELECT e.ctid FROM expired s JOIN chat_events e USING (tenant_id,owner_id,session_id)
      LIMIT batch_size FOR UPDATE OF e SKIP LOCKED
  );
  GET DIAGNOSTICS removed = ROW_COUNT;
  totals := totals || jsonb_build_object('chat_events',removed);
  DELETE FROM chat_sessions WHERE ctid IN (
    SELECT s.ctid FROM chat_sessions s WHERE s.updated_at<cutoff
      AND NOT EXISTS (
        SELECT FROM chat_events e WHERE (e.tenant_id,e.owner_id,e.session_id)=
          (s.tenant_id,s.owner_id,s.session_id)
      )
      AND NOT EXISTS (
        SELECT FROM chat_artifacts a WHERE (a.tenant_id,a.owner_id,a.scope)=
          (s.tenant_id,s.owner_id,s.session_id)
      )
      ORDER BY s.updated_at LIMIT batch_size FOR UPDATE SKIP LOCKED
  );
  GET DIAGNOSTICS removed = ROW_COUNT;
  RETURN totals || jsonb_build_object('chat_sessions',removed);
END
$$;
REVOKE ALL ON FUNCTION public.purge_expired_state(integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.purge_expired_state(integer) TO productivity_privacy;
