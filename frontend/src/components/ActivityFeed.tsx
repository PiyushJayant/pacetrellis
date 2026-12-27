import { useCallback, useState } from 'react';
import { formatDate } from '../lib/time';
import type { WatchInboxResponse, WatchNotification } from '../lib/types';
import { validWatchNotification } from '../lib/workspaceValidators';
import type { ConsoleController } from '../state/useConsoleState';
import { usePanelLoader } from '../state/usePanelLoader';
import { ArrowRightIcon } from './Icons';

const KIND_LABELS: Record<WatchNotification['kind'], string> = {
  task_completed: 'Task completed',
  event_scheduled: 'Event scheduled',
  event_deleted: 'Event deleted',
};

export function ActivityFeed({ ctrl }: { ctrl: ConsoleController }) {
  const disabled = ctrl.busy || !ctrl.trustedOrigin;
  const [notifications, setNotifications] = useState<WatchNotification[]>([]);

  const loadInbox = useCallback(async () => {
    const inboxRes = await ctrl.api<WatchInboxResponse>(
      'watches/inbox',
      undefined,
      false,
      (res) =>
        Boolean(res) &&
        typeof res === 'object' &&
        Array.isArray((res as WatchInboxResponse).notifications) &&
        (res as WatchInboxResponse).notifications.every(validWatchNotification),
    );
    setNotifications(inboxRes.notifications);
  }, [ctrl]);

  const { loaded, loading, error, reload } = usePanelLoader(ctrl, {
    active: ctrl.activeTab === 'activity' && ctrl.signedIn && ctrl.trustedOrigin,
    handlerKey: 'activity',
    load: loadInbox,
    refreshMessage: 'Activity refreshed.',
    fallbackError: 'Unable to load notifications.',
  });

  return (
    <section className="panel" aria-label="Activity notifications">
      <div className="between">
        <p className="section-lead">
          Review delivered task and calendar notifications (up to 50 from the last 30 days).
        </p>
        <button
          type="button"
          className="plain link-btn icon-btn"
          disabled={disabled}
          onClick={() => ctrl.openSection('settings', 'notifications')}
        >
          <span>Notification settings</span>
          <ArrowRightIcon />
        </button>
      </div>
      {error && (
        <div className="warning-row">
          <p className="warning">{error}</p>
          <button type="button" disabled={disabled} onClick={reload}>
            Retry
          </button>
        </div>
      )}
      {loading && !loaded ? (
        <p>Loading activity…</p>
      ) : !loaded ? (
        <p>Open Activity or press Refresh to check recent notifications.</p>
      ) : !notifications.length ? (
        <p>No delivered notifications yet.</p>
      ) : (
        <ul className="data-list" aria-label="Delivered notifications">
          {notifications.map((n) => (
            <li key={n.activity_event_id ?? n.event_id} className="data-item">
              <div className="between">
                <strong>{KIND_LABELS[n.kind]}</strong>
                <span className="badge">{n.source}</span>
              </div>
              <small>
                Item #{n.entity_id} · Delivered {formatDate(n.delivered_at)}
              </small>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
