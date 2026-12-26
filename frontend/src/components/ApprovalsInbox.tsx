import { approvalLabels, statusLabels } from '../lib/labels';
import { formatDate } from '../lib/time';
import { pathId, sameBooking, sameFields, validApproval, validBooking } from '../lib/validators';
import type { ConsoleController } from '../state/useConsoleState';
import { LegacyEvents } from './LegacyEvents';

export function ApprovalsInbox({ ctrl }: { ctrl: ConsoleController }) {
  const disabled = ctrl.busy || !ctrl.trustedOrigin;
  const totalCount = ctrl.inboxCleared ? '–' : String(ctrl.approvals.length + ctrl.bookings.length);

  return (
    <aside aria-labelledby="inbox-title">
      <div className="between">
        <h2 id="inbox-title">Approvals</h2>
        <strong id="count">{totalCount}</strong>
      </div>
      <div ref={ctrl.refs.inboxRef} id="inbox" tabIndex={-1} role="group" aria-labelledby="inbox-title">
        {ctrl.inboxCleared ? (
          <p>Refresh to check for pending changes.</p>
        ) : !ctrl.approvals.length && !ctrl.bookings.length ? (
          <p>No changes waiting for your approval.</p>
        ) : (
          <>
            {ctrl.bookings.map((b) => {
              const when =
                formatDate(b.start, b.timezone) +
                ' (' +
                b.timezone +
                ') for ' +
                b.duration_minutes +
                ' minutes';
              const study = b.study ? 'Study task #' + b.study.task_id + '. ' : '';
              const details = study + when + '. Start in UTC ' + new Date(b.start).toISOString();
              return (
                <section key={b.booking_id} id={'booking-' + b.booking_id}>
                  <strong>{b.title}</strong>
                  <p>{details}</p>
                  {b.description && <p>{b.description}</p>}
                  <small>Expires {formatDate(b.expires_at)}</small>
                  <div className="row">
                    {[true, false].map((approve) => {
                      const label = approve ? 'Book event' : 'Decline';
                      return (
                        <button
                          key={label}
                          type="button"
                          className={approve ? 'primary' : 'plain'}
                          disabled={disabled}
                          onClick={() =>
                            ctrl.confirmChange(
                              label + '?',
                              details +
                                '. Title ' +
                                b.title +
                                (b.description ? '. Description ' + b.description : ''),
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
                          {label}
                        </button>
                      );
                    })}
                  </div>
                </section>
              );
            })}
            {ctrl.approvals.map((a) => {
              const text =
                approvalLabels[a.operation] + (a.status ? ' to ' + statusLabels[a.status] : '');
              const ids = 'Target IDs ' + a.ids.join(', ');
              return (
                <section key={a.approval_id}>
                  <strong>{text}</strong>
                  <p>{ids}</p>
                  <small>Expires {formatDate(a.expires_at)}</small>
                  <div className="row">
                    {(['Approve', 'Decline'] as const).map((label) => (
                      <button
                        key={label}
                        type="button"
                        className={label === 'Approve' ? 'primary' : 'plain'}
                        disabled={disabled}
                        onClick={() =>
                          ctrl.confirmChange(
                            label + ' this change?',
                            text +
                              '. ' +
                              ids +
                              (label === 'Approve' && a.operation.startsWith('delete')
                                ? '. Deletion is permanent.'
                                : ''),
                            label,
                            async () => {
                              await ctrl.submitDecision(
                                'approvals/' + pathId(a.approval_id) + '/' + label.toLowerCase(),
                                { confirmation: label.toUpperCase() },
                                true,
                                (result) =>
                                  validApproval(
                                    result,
                                    label === 'Approve' ? 'approved' : 'declined',
                                  ) &&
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
                        {label}
                      </button>
                    ))}
                  </div>
                </section>
              );
            })}
          </>
        )}
      </div>
      <LegacyEvents ctrl={ctrl} />
    </aside>
  );
}
