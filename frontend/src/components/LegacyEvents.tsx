import { type FormEvent, useState } from 'react';
import { flushSync } from 'react-dom';
import { RequestError } from '../lib/errors';
import { legacyTime, validLegacyZone } from '../lib/time';
import type { LegacyEvent, LegacyPage } from '../lib/types';
import { pathId, validLegacyPage } from '../lib/validators';
import type { ConsoleController } from '../state/useConsoleState';

function LegacyEventForm({ ctrl, entry }: { ctrl: ConsoleController; entry: LegacyEvent }) {
  const [error, setError] = useState('');
  const disabled = ctrl.busy || !ctrl.trustedOrigin;
  const details =
    '#' +
    entry.event_id +
    ' · version ' +
    entry.version +
    ' · ' +
    entry.wall_time.replace('T', ' ') +
    ' · ' +
    entry.duration_minutes +
    ' minutes';

  const onSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = event.currentTarget;
    const tzInput = form.elements.namedItem('timezone') as HTMLInputElement;
    const offsetInput = form.elements.namedItem('offset') as HTMLInputElement;
    const timezone = tzInput.value.trim();
    const offset = offsetInput.value.trim();
    const utc = legacyTime(entry.wall_time, timezone, offset);
    if (!utc) {
      flushSync(() => setError('Check the zone and offset. The local time must exist in that zone.'));
      (validLegacyZone(timezone) ? offsetInput : tzInput).focus();
      return;
    }
    flushSync(() => setError(''));
    const start = entry.wall_time + offset;
    ctrl.confirmChange(
      'Confirm event time zone?',
      entry.title + ' · ' + details + '. ' + start + ' in ' + timezone + ' is ' + utc + ' UTC.',
      'Confirm time zone',
      async () => {
        await ctrl.submitDecision(
          'bookings/legacy/' + pathId(entry.event_id) + '/resolve',
          { timezone, start, version: entry.version, confirmation: 'CONFIRM_TIMEZONE' },
          false,
          (result) => {
            const r = result as { resolved?: unknown; event_id?: unknown } | null;
            return r?.resolved === true && r.event_id === entry.event_id;
          },
        );
        ctrl.discardDecisions();
        ctrl.refs.legacyToggleRef.current?.focus();
        return 'Event time zone saved. Preview your schedule again to check availability.';
      },
    );
  };

  return (
    <form autoComplete="off" onSubmit={onSubmit}>
      <strong>{entry.title}</strong>
      <small>{details}</small>
      <label>
        IANA time zone
        <input name="timezone" required maxLength={64} spellCheck={false} disabled={disabled} />
      </label>
      <label>
        UTC offset (±HH:MM)
        <input name="offset" required maxLength={6} spellCheck={false} disabled={disabled} />
      </label>
      <p role="alert">{error}</p>
      <button type="submit" disabled={disabled}>
        Review time
      </button>
    </form>
  );
}

export function LegacyEvents({ ctrl }: { ctrl: ConsoleController }) {
  const disabled = ctrl.busy || !ctrl.trustedOrigin;

  const loadLegacy = async (beforeId?: number | null) => {
    const path = 'bookings/legacy' + (beforeId ? '?before_id=' + pathId(beforeId) : '');
    const page = await ctrl.api<LegacyPage>(path);
    if (!validLegacyPage(page)) {
      ctrl.closeLegacy();
      throw new RequestError('Cannot verify these event versions. Refresh to review again.');
    }
    ctrl.setLegacy({ open: true, page, beforeId: beforeId ?? null });
    ctrl.refs.legacyRef.current?.focus();
  };

  const page = ctrl.legacy.page;

  return (
    <div className="tools">
      <button
        ref={ctrl.refs.legacyToggleRef}
        type="button"
        id="legacy-toggle"
        aria-controls="legacy"
        aria-expanded={ctrl.legacy.open}
        disabled={disabled}
        onClick={() => {
          if (!ctrl.legacy.open) void ctrl.action(() => loadLegacy());
          else ctrl.closeLegacy();
        }}
      >
        {ctrl.legacy.open ? 'Hide event times' : 'Review missing time zones'}
      </button>
      <div ref={ctrl.refs.legacyRef} id="legacy" tabIndex={-1} hidden={!ctrl.legacy.open}>
        {ctrl.legacy.open && page && (
          <>
            <p>
              {page.events.length
                ? 'Enter the original zone and offset, for example Asia/Kolkata and +05:30. ' +
                  'For a repeated hour, choose the offset that was in effect.'
                : 'No events on this page.'}
            </p>
            {page.events.map((entry) => (
              <LegacyEventForm
                key={entry.event_id + ':' + entry.version}
                ctrl={ctrl}
                entry={entry}
              />
            ))}
            {ctrl.legacy.beforeId !== null && (
              <button
                type="button"
                id="legacy-newest"
                disabled={disabled}
                onClick={() => void ctrl.action(() => loadLegacy())}
              >
                Newest events
              </button>
            )}
            {page.next_before_id !== null && (
              <button
                type="button"
                id="legacy-older"
                disabled={disabled}
                onClick={() => void ctrl.action(() => loadLegacy(page.next_before_id))}
              >
                Older events
              </button>
            )}
          </>
        )}
      </div>
    </div>
  );
}
