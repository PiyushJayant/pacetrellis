import { type FormEvent, useCallback, useEffect, useRef, useState } from 'react';
import { RequestError, SessionClosed } from '../lib/errors';
import { formatDate } from '../lib/time';
import type {
  ErasureRequestRecord,
  ErasureRequestsResponse,
  InvitationsResponse,
  IssuedInvitation,
  MembersResponse,
  PendingInvitation,
  Role,
  TenantMember,
} from '../lib/types';
import { pathId, validUuid } from '../lib/validators';
import {
  validErasureRecord,
  validIssuedInvitation,
  validPendingInvitation,
  validTenantMember,
} from '../lib/workspaceValidators';
import type { ConsoleController } from '../state/useConsoleState';
import { TrashIcon, UserPlusIcon } from './Icons';

const ROLES: ReadonlyArray<Role> = ['viewer', 'member', 'admin', 'owner'];

export function TeamPanel({ ctrl }: { ctrl: ConsoleController }) {
  const disabled = ctrl.busy || !ctrl.trustedOrigin;
  const selfId = ctrl.accountRef.current?.subject_id;
  const [loaded, setLoaded] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [members, setMembers] = useState<TenantMember[]>([]);
  const [invitations, setInvitations] = useState<PendingInvitation[]>([]);
  const [issued, setIssued] = useState<IssuedInvitation[]>([]);
  const [erasureRequests, setErasureRequests] = useState<ErasureRequestRecord[]>([]);
  const [pendingRoles, setPendingRoles] = useState<Record<string, Role>>({});
  const startedRef = useRef(false);

  const loadAdminData = useCallback(async () => {
    const [membersRes, invitationsRes, erasureRes] = await Promise.all([
      ctrl.api<MembersResponse>(
        'tenant/members',
        undefined,
        false,
        (data) =>
          Boolean(data) &&
          typeof data === 'object' &&
          Array.isArray((data as MembersResponse).members) &&
          (data as MembersResponse).members.every(validTenantMember),
      ),
      ctrl.api<InvitationsResponse>(
        'tenant/invitations',
        undefined,
        false,
        (data) =>
          Boolean(data) &&
          typeof data === 'object' &&
          Array.isArray((data as InvitationsResponse).invitations) &&
          (data as InvitationsResponse).invitations.every(validPendingInvitation),
      ),
      ctrl.api<ErasureRequestsResponse>(
        'privacy/erasure-requests',
        undefined,
        false,
        (data) =>
          Boolean(data) &&
          typeof data === 'object' &&
          Array.isArray((data as ErasureRequestsResponse).requests) &&
          (data as ErasureRequestsResponse).requests.every(validErasureRecord),
      ),
    ]);
    setMembers(membersRes.members);
    setInvitations(invitationsRes.invitations);
    setErasureRequests(erasureRes.requests);
    setPendingRoles({});
    setError('');
    setLoaded(true);
    return 'Admin data refreshed.';
  }, [ctrl]);

  useEffect(() => {
    ctrl.registerRefreshHandler('settings:admin', loadAdminData);
    return () => ctrl.registerRefreshHandler('settings:admin', null);
  }, [ctrl, loadAdminData]);

  useEffect(() => {
    if (
      ctrl.activeTab !== 'settings' ||
      ctrl.settingsTab !== 'admin' ||
      !ctrl.signedIn ||
      !ctrl.trustedOrigin ||
      loaded ||
      startedRef.current
    ) {
      return;
    }
    startedRef.current = true;
    let active = true;
    setLoading(true);
    setError('');
    loadAdminData()
      .catch((err) => {
        if (!active || err instanceof SessionClosed) return;
        setError(err instanceof RequestError ? err.message : 'Unable to load admin settings.');
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [ctrl.activeTab, ctrl.settingsTab, ctrl.signedIn, ctrl.trustedOrigin, loaded, loadAdminData]);

  const memberNameById = new Map(members.map((m) => [m.subject_id, m.external_subject]));

  const issueInvitation = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const formEl = event.currentTarget;
    const form = new FormData(formEl);
    const externalSubject = String(form.get('external_subject') ?? '').trim();
    const role = String(form.get('role') ?? 'member') as Role;
    if (!externalSubject || externalSubject.length > 128) {
      ctrl.notice('Enter a member email or identifier (1–128 characters).', true);
      return;
    }
    void ctrl.action(async () => {
      const inv = await ctrl.api<IssuedInvitation>(
        'tenant/invitations',
        { external_subject: externalSubject, role },
        false,
        validIssuedInvitation,
        201,
      );
      setIssued((prev) => [inv, ...prev]);
      formEl.reset();
      await loadAdminData();
      return 'Invitation issued.';
    });
  };

  const cancelInvitation = (invitationId: string) => {
    if (!validUuid(invitationId)) {
      ctrl.notice('Enter a valid invitation UUID.', true);
      return;
    }
    ctrl.confirmChange(
      'Cancel invitation?',
      `Invalidate invitation ${invitationId} immediately.`,
      'Cancel invitation',
      async () => {
        await ctrl.api(
          'tenant/invitations/' + pathId(invitationId),
          undefined,
          false,
          undefined,
          200,
          { method: 'DELETE' },
        );
        setIssued((prev) => prev.filter((item) => item.invitation_id !== invitationId));
        setInvitations((prev) => prev.filter((item) => item.invitation_id !== invitationId));
        ctrl.refs.decisionDialogRef.current?.close();
        return 'Invitation cancelled.';
      },
    );
  };

  const cancelById = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    cancelInvitation(String(form.get('invitation_id') ?? '').trim());
  };

  const updateRole = (member: TenantMember) => {
    const nextRole = pendingRoles[member.subject_id] ?? member.role;
    if (nextRole === member.role) return;
    ctrl.confirmChange(
      'Update member role?',
      `Change ${member.external_subject} from ${member.role} to ${nextRole}.`,
      'Update role',
      async () => {
        await ctrl.api(
          'tenant/members/' + pathId(member.subject_id),
          { role: nextRole },
          false,
          undefined,
          200,
          { method: 'PATCH' },
        );
        ctrl.refs.decisionDialogRef.current?.close();
        await loadAdminData();
        return 'Member role updated.';
      },
    );
  };

  const revokeMember = (member: TenantMember) => {
    ctrl.confirmChange(
      'Revoke membership?',
      `Immediately revoke access for ${member.external_subject} (${member.role}).`,
      'Revoke',
      async () => {
        await ctrl.api(
          'tenant/members/' + pathId(member.subject_id) + '?confirm=true',
          undefined,
          false,
          undefined,
          200,
          { method: 'DELETE' },
        );
        ctrl.refs.decisionDialogRef.current?.close();
        await loadAdminData();
        return 'Membership revoked.';
      },
    );
  };

  const requestMemberErasure = (member: TenantMember) => {
    ctrl.confirmChange(
      'Request member data erasure?',
      `Submit a permanent erasure request for ${member.external_subject} (${member.subject_id}).`,
      'Submit request',
      async () => {
        const created = await ctrl.api<ErasureRequestRecord>(
          'privacy/erasure-requests',
          { subject_id: member.subject_id, confirmation: 'ERASE_SUBJECT_DATA' },
          false,
          validErasureRecord,
          202,
        );
        setErasureRequests((prev) => [
          created,
          ...prev.filter((item) => item.request_id !== created.request_id),
        ]);
        ctrl.refs.decisionDialogRef.current?.close();
        return 'Member erasure request queued.';
      },
    );
  };

  return (
    <section aria-labelledby="team-heading">
      <h2 id="team-heading">Admin</h2>
      <p>Manage workspace members, pending invitations, and tenant erasure requests.</p>
      {error && <p className="warning">{error}</p>}
      <div className="panel-grid">
        <div className="panel-stack">
          <form className="subcard" onSubmit={issueInvitation}>
            <h3>Issue invitation</h3>
            <label htmlFor="invite-subject">Member email or ID</label>
            <input
              id="invite-subject"
              name="external_subject"
              maxLength={128}
              required
              disabled={disabled}
            />
            <label htmlFor="invite-role">Role</label>
            <select id="invite-role" name="role" defaultValue="member" disabled={disabled}>
              {ROLES.map((r) => (
                <option key={r} value={r}>
                  {r}
                </option>
              ))}
            </select>
            <div className="row">
              <button type="submit" className="primary icon-btn" disabled={disabled}>
                <UserPlusIcon />
                <span>Issue invitation</span>
              </button>
            </div>
          </form>
          {issued.length > 0 && (
            <div className="subcard">
              <h3>Recently issued</h3>
              <ul className="data-list" aria-label="Issued invitations">
                {issued.map((inv) => (
                  <li key={inv.invitation_id} className="data-item">
                    <div className="between">
                      <strong className="id-text">{inv.invitation_id}</strong>
                      <span className="badge">{inv.role}</span>
                    </div>
                    <small>Expires {formatDate(inv.expires_at)}</small>
                    <div className="row">
                      <button
                        type="button"
                        className="plain danger"
                        disabled={disabled}
                        onClick={() => cancelInvitation(inv.invitation_id)}
                      >
                        Cancel invitation
                      </button>
                    </div>
                  </li>
                ))}
              </ul>
            </div>
          )}
          <div className="subcard">
            <h3>Pending invitations</h3>
            {loading && !loaded ? (
              <p>Loading invitations…</p>
            ) : !invitations.length ? (
              <p>No active pending invitations.</p>
            ) : (
              <ul className="data-list" aria-label="Pending invitations">
                {invitations.map((inv) => (
                  <li key={inv.invitation_id} className="data-item">
                    <div className="between">
                      <strong className="id-text">{inv.invitation_id}</strong>
                      <span className="badge">{inv.role}</span>
                    </div>
                    <small>
                      Target {inv.target} · Expires {formatDate(inv.expires_at)}
                    </small>
                    <div className="row">
                      <button
                        type="button"
                        className="plain danger"
                        disabled={disabled}
                        onClick={() => cancelInvitation(inv.invitation_id)}
                      >
                        Cancel
                      </button>
                    </div>
                  </li>
                ))}
              </ul>
            )}
            <details className="disclosure">
              <summary>Cancel by invitation ID</summary>
              <form onSubmit={cancelById}>
                <label htmlFor="cancel-invite-id">Invitation UUID</label>
                <div className="inline-controls">
                  <input
                    id="cancel-invite-id"
                    name="invitation_id"
                    maxLength={36}
                    placeholder="UUID"
                    required
                    disabled={disabled}
                  />
                  <button type="submit" className="danger" disabled={disabled}>
                    Cancel
                  </button>
                </div>
              </form>
            </details>
          </div>
        </div>
        <div className="panel-stack">
          <div>
            <h3>Members</h3>
            {loading && !loaded ? (
              <p>Loading members…</p>
            ) : !loaded ? (
              <p>Open Admin or press Refresh to review workspace access.</p>
            ) : !members.length ? (
              <p>No active members found.</p>
            ) : (
              <ul className="data-list" aria-label="Workspace members">
                {members.map((member) => {
                  const isSelf = Boolean(selfId && member.subject_id === selfId);
                  const selectedRole = pendingRoles[member.subject_id] ?? member.role;
                  return (
                    <li key={member.subject_id} className="data-item">
                      <div className="between">
                        <span className="row">
                          <strong>{member.external_subject}</strong>
                          {isSelf && <span className="badge badge-muted">You</span>}
                        </span>
                        <span className="badge">{member.status}</span>
                      </div>
                      <small>{member.subject_id}</small>
                      <div className="inline-controls">
                        <select
                          aria-label={`Role for ${member.external_subject}`}
                          value={selectedRole}
                          disabled={disabled}
                          onChange={(event) => {
                            const nextRole = event.currentTarget.value as Role;
                            setPendingRoles((prev) => ({
                              ...prev,
                              [member.subject_id]: nextRole,
                            }));
                          }}
                        >
                          {ROLES.map((r) => (
                            <option key={r} value={r}>
                              {r}
                            </option>
                          ))}
                        </select>
                        <button
                          type="button"
                          disabled={disabled || selectedRole === member.role}
                          onClick={() => updateRole(member)}
                        >
                          Update role
                        </button>
                        <button
                          type="button"
                          className="plain danger"
                          disabled={disabled || isSelf}
                          title={isSelf ? 'You cannot revoke your own membership.' : undefined}
                          onClick={() => revokeMember(member)}
                        >
                          Revoke
                        </button>
                      </div>
                      <div className="row">
                        <button
                          type="button"
                          className="plain danger icon-btn"
                          disabled={disabled}
                          onClick={() => requestMemberErasure(member)}
                        >
                          <TrashIcon />
                          <span>Request erasure</span>
                        </button>
                      </div>
                    </li>
                  );
                })}
              </ul>
            )}
          </div>
          <div>
            <h3>Admin erasure requests</h3>
            {loading && !loaded ? (
              <p>Loading erasure requests…</p>
            ) : !erasureRequests.length ? (
              <p>No tenant erasure requests recorded.</p>
            ) : (
              <ul className="data-list" aria-label="Tenant erasure requests">
                {erasureRequests.map((req) => {
                  const memberLabel = memberNameById.get(req.subject_id);
                  return (
                    <li key={req.request_id} className="data-item">
                      <div className="between">
                        <strong>{memberLabel ?? req.subject_id}</strong>
                        <span
                          className={
                            req.status === 'failed'
                              ? 'badge badge-danger'
                              : req.status === 'pending'
                                ? 'badge badge-warn'
                                : 'badge'
                          }
                        >
                          {req.status}
                        </span>
                      </div>
                      <small>
                        {memberLabel ? `${req.subject_id} · ` : ''}
                        Requested {formatDate(req.requested_at)}
                        {req.completed_at ? ` · Completed ${formatDate(req.completed_at)}` : ''}
                      </small>
                      {req.failure_code && (
                        <small className="warning">Failure: {req.failure_code}</small>
                      )}
                    </li>
                  );
                })}
              </ul>
            )}
          </div>
        </div>
      </div>
    </section>
  );
}
