import { type FormEvent, useCallback, useEffect, useRef, useState } from 'react';
import { RequestError, SessionClosed } from '../lib/errors';
import { validZone } from '../lib/time';
import type { WatchSettings, WatchSettingsResponse, WatchSource } from '../lib/types';
import { validQuietHours, validWatchSettings } from '../lib/workspaceValidators';
import type { ConsoleController } from '../state/useConsoleState';

const SOURCES: ReadonlyArray<{ source: WatchSource; label: string }> = [
  { source: 'task', label: 'Task updates' },
  { source: 'calendar', label: 'Calendar updates' },
];

export function NotificationSettingsPanel({ ctrl }: { ctrl: ConsoleController }) {
  const disabled = ctrl.busy || !ctrl.trustedOrigin;
  const fallbackZone =
    ctrl.preferredTimeZone || Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';
  const [loaded, setLoaded] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [subscriptions, setSubscriptions] = useState<WatchSettings[]>([]);
  const startedRef = useRef(false);

  const loadSettings = useCallback(async () => {
    const settingsRes = await ctrl.api<WatchSettingsResponse>(
      'watches',
      undefined,
      false,
      (res) =>
        Boolean(res) &&
        typeof res === 'object' &&
        Array.isArray((res as WatchSettingsResponse).subscriptions) &&
        (res as WatchSettingsResponse).subscriptions.every(validWatchSettings),
    );
    setSubscriptions(settingsRes.subscriptions);
    setError('');
    setLoaded(true);
    return 'Notification settings refreshed.';
  }, [ctrl]);

  useEffect(() => {
    ctrl.registerRefreshHandler('settings:notifications', loadSettings);
    return () => ctrl.registerRefreshHandler('settings:notifications', null);
  }, [ctrl, loadSettings]);

  useEffect(() => {
    if (
      ctrl.activeTab !== 'settings' ||
      ctrl.settingsTab !== 'notifications' ||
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
    loadSettings()
      .catch((err) => {
        if (!active || err instanceof SessionClosed) return;
        setError(
          err instanceof RequestError ? err.message : 'Unable to load notification settings.',
        );
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [ctrl.activeTab, ctrl.settingsTab, ctrl.signedIn, ctrl.trustedOrigin, loaded, loadSettings]);

  const saveSource = (source: WatchSource, event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const timezone = String(form.get('timezone') ?? '').trim();
    const muted = form.get('muted') === 'on';
    const quietStart = String(form.get('quiet_start') ?? '').trim();
    const quietEnd = String(form.get('quiet_end') ?? '').trim();
    if (!validZone(timezone)) {
      ctrl.notice('Enter a valid IANA time zone (for example UTC or Asia/Kolkata).', true);
      return;
    }
    if (!validQuietHours(quietStart, quietEnd)) {
      ctrl.notice('Set two different HH:MM quiet-hour boundaries or leave both empty.', true);
      return;
    }
    void ctrl.action(async () => {
      const updated = await ctrl.api<WatchSettingsResponse>(
        'watches/' + source,
        {
          confirmation: 'SUBSCRIBE',
          timezone,
          muted,
          quiet_start: quietStart || null,
          quiet_end: quietEnd || null,
        },
        false,
        (res) =>
          Boolean(res) &&
          typeof res === 'object' &&
          Array.isArray((res as WatchSettingsResponse).subscriptions) &&
          (res as WatchSettingsResponse).subscriptions.every(validWatchSettings),
        200,
        { method: 'PUT' },
      );
      setSubscriptions(updated.subscriptions);
      setLoaded(true);
      setError('');
      return `Saved ${source} watch settings.`;
    });
  };

  const removeSource = (source: WatchSource) => {
    ctrl.confirmChange(
      `Remove ${source} watch?`,
      `Stop delivering ${source} activity alerts to your inbox.`,
      'Remove watch',
      async () => {
        const updated = await ctrl.api<WatchSettingsResponse>(
          'watches/' + source,
          undefined,
          false,
          (res) =>
            Boolean(res) &&
            typeof res === 'object' &&
            Array.isArray((res as WatchSettingsResponse).subscriptions) &&
            (res as WatchSettingsResponse).subscriptions.every(validWatchSettings),
          200,
          { method: 'DELETE' },
        );
        setSubscriptions(updated.subscriptions);
        setLoaded(true);
        setError('');
        ctrl.refs.decisionDialogRef.current?.close();
        return `Removed ${source} watch.`;
      },
    );
  };

  return (
    <section aria-labelledby="notifications-heading">
      <h2 id="notifications-heading">Notifications</h2>
      <p>Manage watch subscriptions, quiet hours, and delivery time zones.</p>
      {error && <p className="warning">{error}</p>}
      {loading && !loaded ? (
        <p>Loading notification settings…</p>
      ) : (
        <div className="panel-grid">
          {SOURCES.map(({ source, label }) => {
            const current = subscriptions.find((s) => s.source === source);
            const formKey = current
              ? `${source}-${current.timezone}-${current.muted}-${current.quiet_start ?? ''}-${current.quiet_end ?? ''}`
              : `${source}-${loaded ? 'none' : 'init'}-${fallbackZone}`;
            return (
              <form
                key={formKey}
                className="subcard"
                onSubmit={(event) => saveSource(source, event)}
              >
                <div className="between">
                  <strong>{label}</strong>
                  <span
                    className={
                      !loaded
                        ? 'badge badge-muted'
                        : current
                          ? current.muted
                            ? 'badge badge-warn'
                            : 'badge'
                          : 'badge badge-muted'
                    }
                  >
                    {!loaded ? 'loading' : current ? (current.muted ? 'muted' : 'active') : 'off'}
                  </span>
                </div>
                <label htmlFor={`watch-zone-${source}`}>Time zone</label>
                <input
                  id={`watch-zone-${source}`}
                  name="timezone"
                  maxLength={80}
                  defaultValue={current?.timezone ?? fallbackZone}
                  disabled={disabled}
                  required
                />
                <div className="settings">
                  <div>
                    <label htmlFor={`watch-start-${source}`}>Quiet start (HH:MM)</label>
                    <input
                      id={`watch-start-${source}`}
                      name="quiet_start"
                      placeholder="22:00"
                      defaultValue={current?.quiet_start ?? ''}
                      disabled={disabled}
                    />
                  </div>
                  <div>
                    <label htmlFor={`watch-end-${source}`}>Quiet end (HH:MM)</label>
                    <input
                      id={`watch-end-${source}`}
                      name="quiet_end"
                      placeholder="07:00"
                      defaultValue={current?.quiet_end ?? ''}
                      disabled={disabled}
                    />
                  </div>
                </div>
                <label className="check-row" htmlFor={`watch-muted-${source}`}>
                  <input
                    id={`watch-muted-${source}`}
                    name="muted"
                    type="checkbox"
                    defaultChecked={current?.muted ?? false}
                    disabled={disabled}
                  />
                  Mute deliveries for {source}
                </label>
                <div className="row">
                  <button type="submit" className="primary" disabled={disabled}>
                    Save watch
                  </button>
                  {current && (
                    <button
                      type="button"
                      className="plain danger"
                      disabled={disabled}
                      onClick={() => removeSource(source)}
                    >
                      Remove watch
                    </button>
                  )}
                </div>
              </form>
            );
          })}
        </div>
      )}
    </section>
  );
}
