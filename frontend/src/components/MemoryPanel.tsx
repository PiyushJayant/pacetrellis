import { type FormEvent, useCallback, useState } from 'react';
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
import { usePanelLoader } from '../state/usePanelLoader';

const TOPIC_META: Record<MemoryTopic, { label: string; hint: string }> = {
  timezone: { label: 'Time zone', hint: 'IANA zone, e.g. Asia/Kolkata or UTC' },
  language: { label: 'Language', hint: 'Preferred response locale' },
  time_format: { label: 'Clock format', hint: '12-hour or 24-hour timestamps' },
  work_hours: { label: 'Work hours', hint: '24-hour range, e.g. 09:00-17:30' },
};

function validMemoryList(data: unknown): data is MemoriesResponse {
  if (!data || typeof data !== 'object') return false;
  const list = (data as MemoriesResponse).memories;
  return (
    Array.isArray(list) &&
    list.every(validMemoryRecord) &&
    new Set(list.map((item) => item.topic)).size === list.length
  );
}

export function MemoryPanel({ ctrl }: { ctrl: ConsoleController }) {
  const disabled = ctrl.busy || !ctrl.trustedOrigin;
  const [memories, setMemories] = useState<MemoryRecord[]>([]);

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
    const res = await ctrl.api<MemoriesResponse>('memories', undefined, false, validMemoryList);
    setMemories(res.memories);
    syncSharedPreferences(res.memories);
  }, [ctrl, syncSharedPreferences]);

  const { loaded, loading, error, setError, reload } = usePanelLoader(ctrl, {
    active:
      ctrl.activeTab === 'settings' &&
      ctrl.settingsTab === 'general' &&
      ctrl.signedIn &&
      ctrl.trustedOrigin,
    handlerKey: 'settings:general',
    load: loadMemories,
    refreshMessage: 'Preferences refreshed.',
    fallbackError: 'Unable to load preferences.',
  });

  const putTopic = (
    topic: MemoryTopic,
    currentVersion: number,
    confirmation: 'SAVE_MEMORY' | 'RECORD_OBSERVATION',
    formEl: HTMLFormElement,
  ) => {
    const form = new FormData(formEl);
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
    const run = async () => {
      const res = await ctrl.api<MemoriesResponse>(
        'memories/' + topic,
        { value, version: currentVersion, confirmation, ttl_days: ttlDays },
        false,
        (data) =>
          validMemoryList(data) &&
          data.memories.length === 1 &&
          data.memories[0].topic === topic,
        200,
        { method: 'PUT' },
      );
      const saved = res.memories[0];
      const next = [...memories.filter((m) => m.topic !== topic), saved];
      setMemories(next);
      syncSharedPreferences(next);
      setError('');
      ctrl.refs.decisionDialogRef.current?.close();
      return confirmation === 'RECORD_OBSERVATION'
        ? `Recorded observation for ${TOPIC_META[topic].label.toLowerCase()}.`
        : `Saved ${TOPIC_META[topic].label.toLowerCase()}.`;
    };
    if (confirmation === 'RECORD_OBSERVATION') {
      ctrl.confirmChange(
        `Record observation for ${TOPIC_META[topic].label.toLowerCase()}?`,
        `Store "${value}" as unconfirmed evidence (3 matching UTC days can suggest a preference).`,
        'Record observation',
        run,
      );
      return;
    }
    void ctrl.action(run);
  };

  const saveTopic = (
    topic: MemoryTopic,
    currentVersion: number,
    event: FormEvent<HTMLFormElement>,
  ) => {
    event.preventDefault();
    putTopic(topic, currentVersion, 'SAVE_MEMORY', event.currentTarget);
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
      {error && (
        <div className="warning-row">
          <p className="warning">{error}</p>
          <button type="button" disabled={disabled} onClick={reload}>
            Retry
          </button>
        </div>
      )}
      {loading && !loaded ? (
        <p>Loading preferences…</p>
      ) : !loaded ? (
        <p>Load workspace preferences before making changes.</p>
      ) : (
        <div className="panel-grid">
          {ALL_MEMORY_TOPICS.map((topic) => {
            const current = memories.find((m) => m.topic === topic);
            const meta = TOPIC_META[topic];
            const canObserve = !current || current.kind === 'observation';
            const needsConfirm =
              current?.kind === 'observation' || current?.kind === 'inference';
            return (
              <form
                key={`${topic}-${current?.version ?? 0}-${current?.value ?? ''}-${current?.kind ?? 'none'}`}
                className="subcard"
                onSubmit={(event) => saveTopic(topic, current?.version ?? 0, event)}
              >
                <div className="between">
                  <strong>{meta.label}</strong>
                  <span
                    className={
                      !current
                        ? 'badge badge-muted'
                        : needsConfirm
                          ? 'badge badge-warn'
                          : 'badge'
                    }
                  >
                    {current ? `${current.kind} · rev ${current.version}` : 'unset'}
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
                    placeholder={topic === 'timezone' ? 'Asia/Kolkata' : '09:00-17:30'}
                    defaultValue={current?.value ?? ''}
                    disabled={disabled}
                    required
                  />
                )}
                <label htmlFor={`memory-ttl-${topic}`}>Retention days (1–90)</label>
                <input
                  id={`memory-ttl-${topic}`}
                  name="ttl_days"
                  type="number"
                  min={1}
                  max={90}
                  defaultValue={30}
                  disabled={disabled}
                  required
                />
                {current && (
                  <small>
                    Source:{' '}
                    {current.source === 'user_confirmed'
                      ? 'confirmed by you'
                      : 'from observations'}
                    {current.evidence_days.length > 0
                      ? ` · Observed on ${current.evidence_days.join(', ')}`
                      : ''}
                    {' · '}Updated {formatDate(current.updated_at)} · Expires{' '}
                    {formatDate(current.expires_at)}
                  </small>
                )}
                <div className="row">
                  <button type="submit" className="primary" disabled={disabled}>
                    {needsConfirm
                      ? `Confirm ${meta.label.toLowerCase()}`
                      : `Save ${meta.label.toLowerCase()}`}
                  </button>
                  {canObserve && (
                    <button
                      type="button"
                      disabled={disabled}
                      onClick={(event) => {
                        const formEl = event.currentTarget.form;
                        if (formEl) {
                          putTopic(topic, current?.version ?? 0, 'RECORD_OBSERVATION', formEl);
                        }
                      }}
                    >
                      Record observation
                    </button>
                  )}
                  {current && (
                    <button
                      type="button"
                      className="plain danger"
                      disabled={disabled}
                      onClick={() => forgetTopic(current)}
                    >
                      Forget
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
