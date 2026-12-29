import { approvalLabels, statusLabels } from './labels';
import { validZone } from './time';
import type {
  Approval,
  ApprovalState,
  Booking,
  BookingState,
  GoalReceipt,
  GoalState,
  StudyPlan,
  UnzonedEvent,
} from './types';

export const pathId = (id: string | number): string => encodeURIComponent(String(id));

export const validId = (id: unknown): id is number =>
  typeof id === 'number' && Number.isSafeInteger(id) && id > 0;

export const validUuid = (id: unknown): id is string =>
  typeof id === 'string' && /^[\da-f]{8}-(?:[\da-f]{4}-){3}[\da-f]{12}$/i.test(id);

export const validTime = (value: unknown): value is string =>
  typeof value === 'string' &&
  /^\d{4}-\d{2}-\d{2}T(?:[01]\d|2[0-3]):\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})$/.test(
    value,
  ) &&
  Number.isFinite(Date.parse(value)) &&
  new Date(value.slice(0, 10)).toISOString().startsWith(value.slice(0, 10));

export function sameFields<T extends object>(
  a: T,
  b: T,
  fields: ReadonlyArray<keyof T>,
): boolean {
  return fields.every((field) => a[field] === b[field]);
}

export function validGoalReceipt(
  result: unknown,
  goal: { outcome: string; deadline: string },
  state: GoalState,
  version: number,
): result is GoalReceipt {
  if (!result || typeof result !== 'object') return false;
  const r = result as Partial<GoalReceipt>;
  return (
    validUuid(r.goal_id) &&
    !('error' in r) &&
    validId(r.version) &&
    r.version === version &&
    r.state === state &&
    r.outcome === goal.outcome &&
    validTime(r.deadline) &&
    Date.parse(r.deadline) === Date.parse(goal.deadline)
  );
}

export function createdGoal(
  result: unknown,
  body: {
    outcome: string;
    source_request: string;
    task_ids: number[];
    max_checks: number;
    check_interval_seconds?: number;
    deadline: string;
  },
): result is GoalReceipt {
  if (!validGoalReceipt(result, body, 'active', 1)) return false;
  const interval = (result as { check_interval_seconds?: unknown }).check_interval_seconds;
  if (
    body.check_interval_seconds !== undefined &&
    interval !== undefined &&
    interval !== body.check_interval_seconds
  ) {
    return false;
  }
  return (
    result.source_request === body.source_request &&
    result.max_checks === body.max_checks &&
    Array.isArray(result.task_ids) &&
    result.task_ids.length === body.task_ids.length &&
    result.task_ids.every((id, i) => id === body.task_ids[i])
  );
}

export function sameBooking(a: Booking, b: Booking): boolean {
  return (
    sameFields(a, b, [
      'booking_id',
      'start',
      'timezone',
      'duration_minutes',
      'title',
      'description',
      'expires_at',
    ]) &&
    (b.study === null
      ? a.study === null
      : a.study !== null &&
        sameFields(a.study, b.study, ['goal_id', 'task_id', 'version']))
  );
}

export function validBooking(b: unknown, state: BookingState): b is Booking {
  if (!b || typeof b !== 'object') return false;
  const item = b as Partial<Booking>;
  return (
    validUuid(item.booking_id) &&
    !('error' in item) &&
    item.state === state &&
    (state === 'approved' ? validId(item.event_id) : item.event_id === null) &&
    validTime(item.start) &&
    validTime(item.expires_at) &&
    validZone(item.timezone) &&
    typeof item.title === 'string' &&
    Boolean(item.title.trim()) &&
    typeof item.description === 'string' &&
    validId(item.duration_minutes) &&
    item.duration_minutes <= 1440 &&
    (item.study === null ||
      (item.study !== undefined &&
        typeof item.study === 'object' &&
        validUuid(item.study.goal_id) &&
        validId(item.study.task_id) &&
        validId(item.study.version)))
  );
}

export function validApproval(a: unknown, state: ApprovalState): a is Approval {
  if (!a || typeof a !== 'object') return false;
  const item = a as Partial<Approval>;
  if (
    !validUuid(item.approval_id) ||
    'error' in item ||
    item.state !== state ||
    !validTime(item.expires_at) ||
    !Array.isArray(item.ids) ||
    !item.ids.length ||
    item.ids.length > 32 ||
    !item.ids.every(validId) ||
    new Set(item.ids).size !== item.ids.length ||
    typeof item.operation !== 'string' ||
    !Object.hasOwn(approvalLabels, item.operation)
  ) {
    return false;
  }
  if (item.targets !== undefined) {
    if (
      !Array.isArray(item.targets) ||
      item.targets.length !== item.ids.length ||
      !item.targets.every((t, i) => validTargetSummary(t) && t.id === item.ids![i])
    ) {
      return false;
    }
  }
  if (item.operation.startsWith('delete_')) {
    return item.status === null && (item.operation.endsWith('s') || item.ids.length === 1);
  }
  return (
    typeof item.status === 'string' &&
    Object.hasOwn(statusLabels, item.status) &&
    (item.operation === 'update_tasks_status' ||
      (item.operation === 'update_task_status' && item.ids.length === 1))
  );
}

export function validTargetSummary(
  value: unknown,
): value is { id: number; title?: string | null; kind?: 'task' | 'note' | 'event' | null } {
  if (!value || typeof value !== 'object') return false;
  const t = value as { id?: unknown; title?: unknown; kind?: unknown };
  return (
    validId(t.id) &&
    (t.title === undefined ||
      t.title === null ||
      (typeof t.title === 'string' && t.title.length <= 180)) &&
    (t.kind === undefined ||
      t.kind === null ||
      ['task', 'note', 'event'].includes(String(t.kind)))
  );
}

export function validPending<T extends object>(
  items: unknown,
  idKey: keyof T,
  validate: (item: unknown, state: 'pending') => item is T,
): items is T[] {
  return (
    Array.isArray(items) &&
    items.length <= 50 &&
    items.every((item) => validate(item, 'pending')) &&
    new Set((items as T[]).map((item) => item[idKey])).size === items.length
  );
}

export function validStudyPlan(
  result: unknown,
  body: { goal_id: string; minutes_per_task: number; daily_limit: number },
  goalVersion: number,
): result is StudyPlan {
  if (!result || typeof result !== 'object') return false;
  const r = result as Partial<StudyPlan>;
  return (
    r.version === goalVersion &&
    validId(r.version) &&
    r.goal_id === body.goal_id &&
    r.minutes_per_task === body.minutes_per_task &&
    r.daily_limit === body.daily_limit &&
    validZone(r.timezone) &&
    validTime(r.horizon_end) &&
    Array.isArray(r.blockers) &&
    r.blockers.every((issue) => typeof issue === 'string') &&
    Array.isArray(r.slots) &&
    Array.isArray(r.missing_ids) &&
    r.missing_ids.every(validId) &&
    Array.isArray(r.unscheduled_ids) &&
    r.unscheduled_ids.every(validId) &&
    r.slots.every(
      (slot) =>
        validId(slot?.task_id) &&
        typeof slot.title === 'string' &&
        Boolean(slot.title.trim()) &&
        validTime(slot.start) &&
        validTime(slot.end) &&
        Date.parse(slot.end) - Date.parse(slot.start) === body.minutes_per_task * 60000,
    )
  );
}

export function validUnzonedEventPage(
  page: unknown,
): page is { events: UnzonedEvent[]; next_before_id: number | null } {
  if (!page || typeof page !== 'object') return false;
  const p = page as { events?: unknown; next_before_id?: unknown };
  if (
    !Array.isArray(p.events) ||
    p.events.length > 20 ||
    !p.events.every(
      (entry: Partial<UnzonedEvent>) =>
        validId(entry?.event_id) &&
        validId(entry.version) &&
        validId(entry.duration_minutes) &&
        typeof entry.title === 'string' &&
        typeof entry.wall_time === 'string' &&
        /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?$/.test(entry.wall_time),
    ) ||
    (p.next_before_id !== null && !validId(p.next_before_id))
  ) {
    return false;
  }
  for (let i = 1; i < p.events.length; i++) {
    if (p.events[i].event_id >= p.events[i - 1].event_id) return false;
  }
  if (
    p.next_before_id !== null &&
    (!p.events.length || p.next_before_id !== p.events[p.events.length - 1].event_id)
  ) {
    return false;
  }
  return true;
}

export function parseSelectedTaskIds(raw: string): number[] | null {
  const value = raw.trim();
  if (!value) return [];
  const parts = value.split(',').map((part) => part.trim());
  const ids = parts.map(Number);
  if (
    parts.length > 32 ||
    parts.some((x) => !/^[1-9][0-9]*$/.test(x)) ||
    ids.some((id) => !Number.isSafeInteger(id)) ||
    new Set(ids).size !== ids.length
  ) {
    return null;
  }
  return ids;
}
