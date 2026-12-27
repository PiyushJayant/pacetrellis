import { approvalLabels, statusLabels } from '../lib/labels';
import { formatDate } from '../lib/time';
import type { Approval } from '../lib/types';
import { pathId, sameBooking, sameFields, validApproval, validBooking } from '../lib/validators';
import type { ConsoleController } from '../state/useConsoleState';
import {
  AlertTriangleIcon,
  ArrowRightIcon,
  CalendarClockIcon,
  CalendarPlusIcon,
  CheckIcon,
  ListChecksIcon,
  TrashIcon,
} from './Icons';

function formatTargets(approval: Approval): string {
  if (approval.targets?.length) {
    return approval.targets
      .map((target) => {
        const prefix = target.kind
          ? `${target.kind[0].toUpperCase()}${target.kind.slice(1)} #${target.id}`
          : `#${target.id}`;
        return target.title ? `${prefix}: ${target.title}` : prefix;
      })
      .join(', ');
  }
  return 'Target IDs ' + approval.ids.join(', ');
}

export function ApprovalsInbox({ ctrl }: { ctrl: ConsoleController }) {
  const disabled = ctrl.busy || !ctrl.trustedOrigin;
  const totalCount = ctrl.inboxCleared ? '–' : String(ctrl.approvals.length + ctrl.bookings.length);
  const taskUpdates = ctrl.approvals.filter((a) => !a.operation.startsWith('delete_'));
  const deletions = ctrl.approvals.filter((a) => a.operation.startsWith('delete_'));

  const renderApprovalCard = (a: Approval, destructive: boolean) => {
    const text = approvalLabels[a.operation] + (a.status ? ' to ' + statusLabels[a.status] : '');
    const targetText = formatTargets(a);
    const approveLabel = destructive ? 'Delete' : 'Approve';
    return (
      <section key={a.approval_id} className={destructive ? 'approval-danger' : undefined}>
        <strong>{text}</strong>
        <p>{targetText}</p>
        <small>Expires {formatDate(a.expires_at)}</small>
        <div className="row">
          {([
            { label: approveLabel, approve: true },
            { label: 'Decline', approve: false },
          ] as const).map(({ label, approve }) => (
            <button
              key={label}
              type="button"
              className={
                approve ? (destructive ? 'danger-solid icon-btn' : 'primary icon-btn') : 'plain'
              }
              disabled={disabled}
              onClick={() =>
                ctrl.confirmChange(
                  (approve && destructive ? 'Delete permanently?' : label + ' this change?'),
                  text +
                    '. ' +
                    targetText +
                    (approve && destructive ? '. Deletion is permanent.' : ''),
                  label,
                  async () => {
                    const verb = approve ? 'approve' : 'decline';
                    await ctrl.submitDecision(
                      'approvals/' + pathId(a.approval_id) + '/' + verb,
                      { confirmation: verb.toUpperCase() },
                      true,
                      (result) =>
                        validApproval(result, approve ? 'approved' : 'declined') &&
                        sameFields(result, a, [
                          'approval_id',
                          'operation',
                          'status',
                          'expires_at',
                        ]) &&
                        result.ids.length === a.ids.length &&
                        result.ids.every((id, i) => id === a.ids[i]),
                    );
                    ctrl.discardDecisions();
                    await ctrl.refresh();
                    return 'Decision recorded.';
                  },
                )
              }
            >
              {approve && (destructive ? <TrashIcon /> : <CheckIcon />)}
              <span>{label}</span>
            </button>
          ))}
        </div>
      </section>
    );
  };

  return (
    <aside aria-labelledby="inbox-title">
      <div className="between">
        <h2 id="inbox-title">Approvals</h2>
        <strong id="count">{totalCount}</strong>
      </div>
      <div
        ref={ctrl.refs.inboxRef}
        id="inbox"
        tabIndex={-1}
        role="group"
        aria-labelledby="inbox-title"
      >
        {ctrl.inboxCleared ? (
          <p>Refresh to check for pending changes.</p>
        ) : !ctrl.approvals.length && !ctrl.bookings.length ? (
          <p>No changes waiting for your approval.</p>
        ) : (
          <>
            {ctrl.bookings.length > 0 && (
              <div className="approval-group" role="group" aria-label="Calendar bookings">
                <h3 className="approval-group-title inline-icon-text">
                  <CalendarClockIcon />
                  <span>Calendar bookings</span>
                </h3>
                {ctrl.bookings.map((b) => {
                  const when =
                    formatDate(b.start, b.timezone) +
                    ' (' +
                    b.timezone +
                    ') for ' +
                    b.duration_minutes +
                    ' minutes';
                  const study = b.study ? 'Study task #' + b.study.task_id + '. ' : '';
                  const isoUtc = new Date(b.start).toISOString();
                  const details = study + when + '. ' + formatDate(b.start, 'UTC') + ' UTC';
                  const confirmDetails =
                    details +
                    ' (' +
                    isoUtc +
                    '). Title ' +
                    b.title +
                    (b.description ? '. Description ' + b.description : '');
                  return (
                    <section key={b.booking_id} id={'booking-' + b.booking_id}>
                      <strong>{b.title}</strong>
                      <p title={isoUtc}>{details}</p>
                      {b.description && <p>{b.description}</p>}
                      <small>Expires {formatDate(b.expires_at)}</small>
                      <div className="row">
                        {[true, false].map((approve) => {
                          const label = approve ? 'Book event' : 'Decline';
                          return (
                            <button
                              key={label}
                              type="button"
                              className={approve ? 'primary icon-btn' : 'plain'}
                              disabled={disabled}
                              onClick={() =>
                                ctrl.confirmChange(
                                  label + '?',
                                  confirmDetails,
                                  label,
                                  async () => {
                                    await ctrl.submitDecision(
                                      'bookings/' +
                                        pathId(b.booking_id) +
                                        (approve ? '/approve' : '/decline'),
                                      { confirmation: approve ? 'BOOK_EVENT' : 'DECLINE' },
                                      true,
                                      (result) =>
                                        validBooking(result, approve ? 'approved' : 'declined') &&
                                        sameBooking(result, b),
                                    );
                                    ctrl.discardDecisions();
                                    await ctrl.refresh();
                                    return approve ? 'Event booked.' : 'Booking declined.';
                                  },
                                )
                              }
                            >
                              {approve && <CalendarPlusIcon />}
                              <span>{label}</span>
                            </button>
                          );
                        })}
                      </div>
                    </section>
                  );
                })}
              </div>
            )}
            {taskUpdates.length > 0 && (
              <div className="approval-group" role="group" aria-label="Task updates">
                <h3 className="approval-group-title inline-icon-text">
                  <ListChecksIcon />
                  <span>Task updates</span>
                </h3>
                {taskUpdates.map((a) => renderApprovalCard(a, false))}
              </div>
            )}
            {deletions.length > 0 && (
              <div
                className="approval-group approval-group-danger"
                role="group"
                aria-label="Destructive deletions"
              >
                <h3 className="approval-group-title inline-icon-text">
                  <AlertTriangleIcon />
                  <span>Destructive deletions</span>
                </h3>
                {deletions.map((a) => renderApprovalCard(a, true))}
              </div>
            )}
          </>
        )}
      </div>
      <div className="tools">
        <button
          type="button"
          className="plain link-btn icon-btn"
          disabled={disabled}
          onClick={() => ctrl.openSection('settings', 'calendar')}
        >
          <span>Fix missing event time zones</span>
          <ArrowRightIcon />
        </button>
      </div>
    </aside>
  );
}
