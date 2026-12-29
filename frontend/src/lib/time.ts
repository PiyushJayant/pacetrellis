let preferredHour12: boolean | undefined;

export function setClockPreference(format: '12h' | '24h' | null): void {
  preferredHour12 = format === '12h' ? true : format === '24h' ? false : undefined;
}

export function formatDate(value: string, timeZone?: string): string {
  return new Date(value).toLocaleString(undefined, {
    dateStyle: 'medium',
    timeStyle: 'short',
    timeZone,
    ...(preferredHour12 === undefined ? {} : { hour12: preferredHour12 }),
  });
}

export function formatTime(value: string, timeZone?: string): string {
  return new Date(value).toLocaleTimeString(undefined, {
    hour: 'numeric',
    minute: '2-digit',
    timeZone,
    ...(preferredHour12 === undefined ? {} : { hour12: preferredHour12 }),
  });
}

export function validZone(zone: unknown): zone is string {
  if (typeof zone !== 'string' || !zone || zone.length > 80) return false;
  try {
    new Intl.DateTimeFormat(undefined, { timeZone: zone });
    return true;
  } catch {
    return false;
  }
}

export function validEventZone(zone: string): boolean {
  return zone.length <= 64 && /^(UTC|[A-Za-z_]+\/[A-Za-z_0-9+/-]+)$/.test(zone) && validZone(zone);
}

export function resolveEventTime(wall: string, zone: string, offset: string): string | undefined {
  // Round-trip the explicitly chosen instant. Both occurrences of a repeated
  // hour are valid, but a skipped hour cannot round-trip with any offset.
  if (
    !validEventZone(zone) ||
    !/^[+-](?:[01]\d|2[0-3]):[0-5]\d$/.test(offset) ||
    offset === '-00:00'
  ) {
    return undefined;
  }
  const instant = new Date(wall + offset);
  try {
    const parts = new Intl.DateTimeFormat('en-US', {
      timeZone: zone,
      year: 'numeric',
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
      hourCycle: 'h23',
    }).formatToParts(instant);
    const local = Object.fromEntries(parts.map((p) => [p.type, p.value]));
    const day = [local.year, local.month, local.day].join('-');
    const time = [local.hour, local.minute, local.second].join(':');
    if (day + 'T' + time === wall.slice(0, 19)) {
      // JavaScript Date truncates PostgreSQL's fractional seconds to milliseconds.
      return instant.toISOString().slice(0, 19) + wall.slice(19) + 'Z';
    }
  } catch {
    // Unknown IANA zone or invalid date. Leave the event unchanged.
  }
  return undefined;
}

export type DeadlineCheck =
  | { ok: true; iso: string }
  | { ok: false; reason: 'missing' | 'repeated' };

export function validateLocalDeadline(rawValue: string): DeadlineCheck {
  const deadline = new Date(rawValue);
  // The Date constructor silently moves a skipped hour past a DST gap.
  const wall = new Date(deadline.getTime() - deadline.getTimezoneOffset() * 60000);
  if (
    !Number.isFinite(wall.getTime()) ||
    wall.toISOString().slice(0, 16) !== rawValue.slice(0, 16)
  ) {
    return { ok: false, reason: 'missing' };
  }
  // A repeated time round-trips under both offsets. Check either side of the
  // change without assuming that the clock moves by exactly one hour.
  const repeated = [-1, 1].some((days) => {
    const offset = new Date(deadline.getTime() + days * 86400000).getTimezoneOffset();
    return (
      offset !== deadline.getTimezoneOffset() &&
      new Date(wall.getTime() + offset * 60000).getTimezoneOffset() === offset
    );
  });
  if (repeated) return { ok: false, reason: 'repeated' };
  return { ok: true, iso: deadline.toISOString() };
}
