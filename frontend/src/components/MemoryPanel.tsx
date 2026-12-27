import { type FormEvent, useCallback, useEffect, useRef, useState } from 'react';
import { RequestError, SessionClosed } from '../lib/errors';
import { formatDate } from '../lib/time';
import type { ClockFormat, MemoriesResponse, MemoryRecord, MemoryTopic } from '../lib/types';
import {
  ALL_MEMORY_TOPICS,
  ALLOWED_LANGUAGES,
  ALLOWED_TIME_FORMATS,
  validMemoryRecord,
  validMemoryValue,
} from '../lib/workspaceValidators';
import type { ConsoleController } from '../state/useConsoleState';

const TOPIC_META: Record<MemoryTopic, { label: string; hint: string }> = {
  timezone: { label: 'Time zone', hint: 'IANA zone, e.g. Asia/Kolkata or UTC' },
  language: { label: 'Language', hint: 'Preferred response locale' },
  time_format: { label: 'Clock format', hint: '12-hour or 24-hour timestamps' },
  work_hours: { label: 'Work hours', hint: '24-hour range, e.g. 09:00-17:30' },
};

export function MemoryPanel({ ctrl }: { ctrl: ConsoleController }) {
  const disabled = ctrl.busy || !ctrl.trustedOrigin;
  const [loaded, setLoaded] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [memories, setMemories] = useState<MemoryRecord[]>([]);
  const startedRef = useRef(false);

  const syncSharedPreferences = useCallback(
    (records: MemoryRecord[]) => {
      const tz = records.find((m) => m.topic === 'timezone')?.value ?? null;
      const fmt = records.find((m) => m.topic === 'time_format')?.value;
      ctrl.setPreferredTimeZone(tz);
      ctrl.setClockFormat(fmt === '12h' || fmt === '24h' ? (fmt as ClockFormat) : null);
    },
    [ctrl],
  );

  const loadMemories = useCallback(async () => {
    const res = await ctrl.api<MemoriesResponse>(
      'memories',
      undefined,
      false,
      (data) =>
        Boolean(data) &&
        typeof data === 'object' &&
        Array.isArray((data as MemoriesResponse).memories) &&
        (data as MemoriesResponse).memories.every(validMemoryRecord),
    );
    setMemories(res.memories);
    syncSharedPreferences(res.memories);
    setError('');
    setLoaded(true);
    return 'Preferences refreshed.';
  }, [ctrl, syncSharedPreferences]);

  useEffect(() => {
    ctrl.registerRefreshHandler('settings:general', loadMemories);
    return () => ctrl.registerRefreshHandler('settings:general', null);
  }, [ctrl, loadMemories]);

  useEffect(() => {
    if (
      ctrl.activeTab !== 'settings' ||
      ctrl.settingsTab !== 'general' ||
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
    loadMemories()
      .catch((err) => {
        if (!active || err instanceof SessionClosed) return;
        setError(err instanceof RequestError ? err.message : 'Unable to load preferences.');
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [ctrl.activeTab, ctrl.settingsTab, ctrl.signedIn, ctrl.trustedOrigin, loaded, loadMemories]);

  const saveTopic = (
    topic: MemoryTopic,
    currentVersion: number,
    event: FormEvent<HTMLFormElement>,
  ) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const value = String(form.get('value') ?? '').trim();
    const ttlDays = Number(form.get('ttl_days') ?? 30);
    if (!validMemoryValue(topic, value)) {
      ctrl.notice(`Enter a valid value for ${TOPIC_META[topic].label.toLowerCase()}.`, true);
      return;
    }
    if (!Number.isInteger(ttlDays) || ttlDays < 1 || ttlDays > 90) {
      ctrl.notice('Retention days must be between 1 and 90.', true);
      return;
    }
    void ctrl.action(async () => {
      const res = await ctrl.api<MemoriesResponse>(
        'memories/' + topic,
        { value, version: currentVersion, confirmation: 'SAVE_MEMORY', ttl_days: ttlDays },
        false,
        (data) =>
          Boolean(data) &&
          typeof data === 'object' &&
          Array.isArray((data as MemoriesResponse).memories) &&
          (data as MemoriesResponse).memories.length === 1 &&
          validMemoryRecord((data as MemoriesResponse).memories[0]),
        200,
        { method: 'PUT' },
      );
      const saved = res.memories[0];
      const next = [...memories.filter((m) => m.topic !== topic), saved];
      setMemories(next);
      syncSharedPreferences(next);
      setError('');
      setLoaded(true);
      return `Saved ${TOPIC_META[topic].label.toLowerCase()}.`;
    });
  };

  const forgetTopic = (record: MemoryRecord) => {
    ctrl.confirmChange(
      `Forget ${TOPIC_META[record.topic].label.toLowerCase()}?`,
      `Remove the saved value "${record.value}" from workspace preferences.`,
      'Forget',
      async () => {
        await ctrl.api<{ deleted: boolean }>(
          'memories/' + record.topic,
          { version: record.version, confirmation: 'FORGET_MEMORY' },
          false,
          (data) => Boolean(data) && (data as { deleted?: boolean }).deleted === true,
          200,
          { method: 'DELETE' },
        );
        const next = memories.filter((m) => m.topic !== record.topic);
        setMemories(next);
        syncSharedPreferences(next);
        ctrl.refs.decisionDialogRef.current?.close();
        return `Forgot ${TOPIC_META[record.topic].label.toLowerCase()}.`;
      },
    );
  };

  return (
    <section aria-labelledby="memory-heading">
      <h2 id="memory-heading">General &amp; scheduling</h2>
      <p>Configure default time zone, language, clock format, and daily working hours.</p>
      {error && <p className="warning">{error}</p>}
      {loading && !loaded ? (
        <p>Loading preferences…</p>
      ) : (
        <div className="panel-grid">
          {ALL_MEMORY_TOPICS.map((topic) => {
            const current = memories.find((m) => m.topic === topic);
            const meta = TOPIC_META[topic];
            return (
              <form
                key={`${topic}-${current?.version ?? 0}-${current?.value ?? ''}`}
                className="subcard"
                onSubmit={(event) => saveTopic(topic, current?.version ?? 0, event)}
              >
                <div className="between">
                  <strong>{meta.label}</strong>
                  <span className={current ? 'badge' : 'badge badge-muted'}>
                    {current ? `Revision ${current.version}` : 'unset'}
                  </span>
                </div>
                <small>{meta.hint}</small>
                <label htmlFor={`memory-value-${topic}`}>Value</label>
                {topic === 'language' ? (
                  <select
                    id={`memory-value-${topic}`}
                    name="value"
                    defaultValue={current?.value ?? 'en'}
                    disabled={disabled}
                  >
                    {ALLOWED_LANGUAGES.map((lang) => (
                      <option key={lang} value={lang}>
                        {lang}
                      </option>
                    ))}
                  </select>
                ) : topic === 'time_format' ? (
                  <select
                    id={`memory-value-${topic}`}
                    name="value"
                    defaultValue={current?.value ?? '24h'}
                    disabled={disabled}
                  >
                    {ALLOWED_TIME_FORMATS.map((fmt) => (
                      <option key={fmt} value={fmt}>
                        {fmt}
                      </option>
                    ))}
                  </select>
                ) : (
                  <input
                    id={`memory-value-${topic}`}
                    name="value"
                    maxLength={64}
                    defaultValue={current?.value ?? ''}
                    placeholder={topic === 'work_hours' ? '09:00-17:30' : 'UTC'}
                    disabled={disabled}
                    required
                  />
                )}
                <div className="row">
                  <button type="submit" className="primary" disabled={disabled}>
                    Save
                  </button>
                </div>
                <details className="disclosure">
                  <summary>Expiration &amp; removal</summary>
                  <label htmlFor={`memory-ttl-${topic}`}>Keep for (days, 1–90)</label>
                  <input
                    id={`memory-ttl-${topic}`}
                    name="ttl_days"
                    type="number"
                    min={1}
                    max={90}
                    defaultValue={30}
                    required
                    disabled={disabled}
                  />
                  {current && (
                    <>
                      <small>
                        Expires {formatDate(current.expires_at)} ·{' '}
                        {current.source.replaceAll('_', ' ')}
                      </small>
                      <div className="row">
                        <button
                          type="button"
                          className="plain danger"
                          disabled={disabled}
                          onClick={() => forgetTopic(current)}
                        >
                          Forget
                        </button>
                      </div>
                    </>
                  )}
                </details>
              </form>
            );
          })}
        </div>
      )}
    </section>
  );
}
