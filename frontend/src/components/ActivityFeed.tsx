import { useCallback, useEffect, useRef, useState } from 'react';
import { RequestError, SessionClosed } from '../lib/errors';
import { formatDate } from '../lib/time';
import type { WatchInboxResponse, WatchNotification } from '../lib/types';
import { validWatchNotification } from '../lib/workspaceValidators';
import type { ConsoleController } from '../state/useConsoleState';

const KIND_LABELS: Record<WatchNotification['kind'], string> = {
  task_completed: 'Task completed',
  event_scheduled: 'Event scheduled',
  event_deleted: 'Event deleted',
};

export function ActivityFeed({ ctrl }: { ctrl: ConsoleController }) {
  const disabled = ctrl.busy || !ctrl.trustedOrigin;
  const [loaded, setLoaded] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [notifications, setNotifications] = useState<WatchNotification[]>([]);
  const startedRef = useRef(false);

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
    setError('');
    setLoaded(true);
    return 'Activity refreshed.';
  }, [ctrl]);

  useEffect(() => {
    ctrl.registerRefreshHandler('activity', loadInbox);
    return () => ctrl.registerRefreshHandler('activity', null);
  }, [ctrl, loadInbox]);

  useEffect(() => {
    if (
      ctrl.activeTab !== 'activity' ||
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
    loadInbox()
      .catch((err) => {
        if (!active || err instanceof SessionClosed) return;
        setError(err instanceof RequestError ? err.message : 'Unable to load notifications.');
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [ctrl.activeTab, ctrl.signedIn, ctrl.trustedOrigin, loaded, loadInbox]);

  return (
    <section className="panel" aria-labelledby="activity-heading">
      <div className="between">
        <div>
          <h2 id="activity-heading">Activity</h2>
          <p>Review delivered task and calendar notifications.</p>
        </div>
        <button
          type="button"
          className="plain link-btn"
          disabled={disabled}
          onClick={() => ctrl.openSection('settings', 'notifications')}
        >
          Notification settings →
        </button>
      </div>
      {error && <p className="warning">{error}</p>}
      {loading && !loaded ? (
        <p>Loading activity…</p>
      ) : !loaded ? (
        <p>Open Activity or press Refresh to check recent notifications.</p>
      ) : !notifications.length ? (
        <p>No delivered notifications yet.</p>
      ) : (
        <ul className="data-list" aria-label="Delivered notifications">
          {notifications.map((n) => (
            <li key={n.activity_event_id} className="data-item">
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
