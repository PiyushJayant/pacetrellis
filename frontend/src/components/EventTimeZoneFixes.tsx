import { type FormEvent, useCallback, useEffect, useState } from 'react';
import { flushSync } from 'react-dom';
import { RequestError } from '../lib/errors';
import { resolveEventTime, validEventZone } from '../lib/time';
import type { UnzonedEvent, UnzonedEventPage } from '../lib/types';
import { pathId, validUnzonedEventPage } from '../lib/validators';
import type { ConsoleController } from '../state/useConsoleState';

function EventTimeZoneForm({ ctrl, entry }: { ctrl: ConsoleController; entry: UnzonedEvent }) {
  const [error, setError] = useState('');
  const disabled = ctrl.busy || !ctrl.trustedOrigin;
  const details =
    '#' +
    entry.event_id +
    ' · revision ' +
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
    const utc = resolveEventTime(entry.wall_time, timezone, offset);
    if (!utc) {
      flushSync(() => setError('Check the zone and offset. The local time must exist in that zone.'));
      (validEventZone(timezone) ? offsetInput : tzInput).focus();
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
        ctrl.refs.timeZoneToggleRef.current?.focus();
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

export function EventTimeZoneFixes({ ctrl }: { ctrl: ConsoleController }) {
  const disabled = ctrl.busy || !ctrl.trustedOrigin;

  const loadEvents = useCallback(
    async (beforeId?: number | null) => {
      const path = 'bookings/legacy' + (beforeId ? '?before_id=' + pathId(beforeId) : '');
      const page = await ctrl.api<UnzonedEventPage>(path);
      if (!validUnzonedEventPage(page)) {
        ctrl.closeTimeZoneFixes();
        throw new RequestError('Cannot verify these event revisions. Refresh to review again.');
      }
      ctrl.setTimeZoneFixes({ open: true, page, beforeId: beforeId ?? null });
      ctrl.refs.timeZoneFixesRef.current?.focus();
      return 'Calendar time zones refreshed.';
    },
    [ctrl],
  );

  useEffect(() => {
    ctrl.registerRefreshHandler('settings:calendar', () => loadEvents(ctrl.timeZoneFixes.beforeId));
    return () => ctrl.registerRefreshHandler('settings:calendar', null);
  }, [ctrl, loadEvents]);

  const page = ctrl.timeZoneFixes.page;

  return (
    <section aria-labelledby="calendar-tz-heading">
      <h2 id="calendar-tz-heading">Calendar time zones</h2>
      <p>
        Review calendar events that are missing explicit time zone offsets and assign their original
        time zone before scheduling study blocks.
      </p>
      <div className="row">
        <button
          ref={ctrl.refs.timeZoneToggleRef}
          type="button"
          id="legacy-toggle"
          aria-controls="legacy"
          aria-expanded={ctrl.timeZoneFixes.open}
          disabled={disabled}
          onClick={() => {
            if (!ctrl.timeZoneFixes.open) void ctrl.action(() => loadEvents());
            else ctrl.closeTimeZoneFixes();
          }}
        >
          {ctrl.timeZoneFixes.open ? 'Hide event times' : 'Review missing time zones'}
        </button>
      </div>
      <div
        ref={ctrl.refs.timeZoneFixesRef}
        id="legacy"
        tabIndex={-1}
        hidden={!ctrl.timeZoneFixes.open}
      >
        {ctrl.timeZoneFixes.open && page && (
          <>
            <p>
              {page.events.length
                ? 'Enter the original zone and offset, for example Asia/Kolkata and +05:30. ' +
                  'For a repeated hour, choose the offset that was in effect.'
                : 'No events on this page.'}
            </p>
            {page.events.map((entry) => (
              <EventTimeZoneForm
                key={entry.event_id + ':' + entry.version}
                ctrl={ctrl}
                entry={entry}
              />
            ))}
            <div className="row">
              {ctrl.timeZoneFixes.beforeId !== null && (
                <button
                  type="button"
                  id="legacy-newest"
                  disabled={disabled}
                  onClick={() => void ctrl.action(() => loadEvents())}
                >
                  Newest events
                </button>
              )}
              {page.next_before_id !== null && (
                <button
                  type="button"
                  id="legacy-older"
                  disabled={disabled}
                  onClick={() => void ctrl.action(() => loadEvents(page.next_before_id))}
                >
                  Older events
                </button>
              )}
            </div>
          </>
        )}
      </div>
    </section>
  );
}
