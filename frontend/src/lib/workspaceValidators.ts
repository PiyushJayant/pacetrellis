import { validZone } from './time';
import type {
  ErasureRequestRecord,
  GoalTasksResponse,
  IssuedInvitation,
  MemoryRecord,
  MemoryTopic,
  NoteDetail,
  PendingInvitation,
  Role,
  SearchMatch,
  SkillTemplate,
  TargetSummary,
  TenantMember,
  WatchNotification,
  WatchSettings,
  WorkflowRun,
} from './types';
import { validId, validTime, validUuid } from './validators';

export const ALLOWED_LANGUAGES = ['en', 'hi', 'es', 'fr', 'de', 'ja', 'pt'] as const;
export const ALLOWED_TIME_FORMATS = ['12h', '24h'] as const;
export const ALL_MEMORY_TOPICS: ReadonlyArray<MemoryTopic> = [
  'timezone',
  'language',
  'time_format',
  'work_hours',
];

const CLOCK_RE = /^(?:[01]\d|2[0-3]):[0-5]\d$/;
const WORK_HOURS_RE = /^(?:[01]\d|2[0-3]):[0-5]\d-(?:[01]\d|2[0-3]):[0-5]\d$/;
const ROLES: ReadonlyArray<Role> = ['owner', 'admin', 'member', 'viewer'];

export const validClock = (value: string): boolean => CLOCK_RE.test(value);

export function validQuietHours(start: string, end: string): boolean {
  const s = start.trim();
  const e = end.trim();
  if (!s && !e) return true;
  if (!s || !e) return false;
  return validClock(s) && validClock(e) && s !== e;
}

export function validMemoryValue(topic: MemoryTopic, raw: string): boolean {
  const value = raw.trim();
  if (!value || value.length > 64) return false;
  if (topic === 'timezone') {
    return /^(UTC|[A-Za-z_]+\/[A-Za-z_0-9+/-]+)$/.test(value) && validZone(value);
  }
  if (topic === 'language') {
    return (ALLOWED_LANGUAGES as readonly string[]).includes(value);
  }
  if (topic === 'time_format') {
    return (ALLOWED_TIME_FORMATS as readonly string[]).includes(value);
  }
  return WORK_HOURS_RE.test(value) && value.slice(0, 5) < value.slice(6, 11);
}

export function validWatchSettings(value: unknown): value is WatchSettings {
  if (!value || typeof value !== 'object') return false;
  const w = value as Partial<WatchSettings>;
  return (
    (w.source === 'task' || w.source === 'calendar') &&
    validZone(w.timezone) &&
    typeof w.muted === 'boolean' &&
    ((w.quiet_start === null && w.quiet_end === null) ||
      (typeof w.quiet_start === 'string' &&
        typeof w.quiet_end === 'string' &&
        validClock(w.quiet_start) &&
        validClock(w.quiet_end) &&
        w.quiet_start !== w.quiet_end))
  );
}

export function validWatchNotification(value: unknown): value is WatchNotification {
  if (!value || typeof value !== 'object') return false;
  const n = value as Partial<WatchNotification>;
  return (
    validId(n.activity_event_id ?? n.event_id) &&
    validId(n.entity_id) &&
    ['task_completed', 'event_scheduled', 'event_deleted'].includes(String(n.kind)) &&
    (n.source === 'task' || n.source === 'calendar') &&
    typeof n.delivered_at === 'string'
  );
}

export function validSearchMatch(value: unknown): value is SearchMatch {
  if (!value || typeof value !== 'object') return false;
  const m = value as Partial<SearchMatch>;
  return (
    validId(m.note_id) &&
    typeof m.title === 'string' &&
    typeof m.excerpt === 'string' &&
    validTime(m.created_at) &&
    typeof m.score === 'number' &&
    Number.isFinite(m.score) &&
    m.score >= 0 &&
    m.score <= 1 &&
    ['lexical', 'semantic', 'hybrid'].includes(String(m.source))
  );
}

export function validMemoryRecord(value: unknown): value is MemoryRecord {
  if (!value || typeof value !== 'object') return false;
  const m = value as Partial<MemoryRecord>;
  return (
    ALL_MEMORY_TOPICS.includes(m.topic as MemoryTopic) &&
    typeof m.value === 'string' &&
    validMemoryValue(m.topic as MemoryTopic, m.value) &&
    validId(m.version) &&
    validTime(m.updated_at) &&
    validTime(m.expires_at)
  );
}

export function validSkillTemplate(value: unknown): value is SkillTemplate {
  if (!value || typeof value !== 'object') return false;
  const s = value as Partial<SkillTemplate>;
  return (
    (s.skill === 'learning-sequence/v1' || s.skill === 'parallel-review/v1') &&
    typeof s.description === 'string' &&
    Boolean(s.description.trim())
  );
}

export function validWorkflowRun(value: unknown): value is WorkflowRun {
  if (!value || typeof value !== 'object') return false;
  const w = value as Partial<WorkflowRun>;
  return (
    validUuid(w.run_id) &&
    validUuid(w.goal_id) &&
    validId(w.version) &&
    ['active', 'paused', 'completed', 'failed', 'cancelled'].includes(String(w.state)) &&
    Array.isArray(w.steps) &&
    w.steps.every(
      (step) =>
        step &&
        typeof step === 'object' &&
        validId(step.task_id) &&
        Array.isArray(step.depends_on) &&
        step.depends_on.every(validId) &&
        (step.title === undefined || step.title === null || typeof step.title === 'string'),
    )
  );
}

export function validTenantMember(value: unknown): value is TenantMember {
  if (!value || typeof value !== 'object') return false;
  const m = value as Partial<TenantMember>;
  return (
    validUuid(m.subject_id) &&
    typeof m.external_subject === 'string' &&
    ROLES.includes(m.role as Role) &&
    typeof m.status === 'string'
  );
}

export function validIssuedInvitation(value: unknown): value is IssuedInvitation {
  if (!value || typeof value !== 'object') return false;
  const inv = value as Partial<IssuedInvitation>;
  return (
    validUuid(inv.invitation_id) &&
    validTime(inv.expires_at) &&
    ROLES.includes(inv.role as Role)
  );
}

export function validPendingInvitation(value: unknown): value is PendingInvitation {
  if (!value || typeof value !== 'object') return false;
  const inv = value as Partial<PendingInvitation>;
  return (
    validUuid(inv.invitation_id) &&
    validUuid(inv.target) &&
    validUuid(inv.actor) &&
    ROLES.includes(inv.role as Role) &&
    validTime(inv.created_at) &&
    validTime(inv.expires_at)
  );
}

export function validTargetSummary(value: unknown): value is TargetSummary {
  if (!value || typeof value !== 'object') return false;
  const t = value as Partial<TargetSummary>;
  return (
    validId(t.id) &&
    (t.title === undefined || t.title === null || typeof t.title === 'string') &&
    (t.kind === undefined || t.kind === null || ['task', 'note', 'event'].includes(String(t.kind)))
  );
}

export function validGoalTasks(value: unknown): value is GoalTasksResponse {
  if (!value || typeof value !== 'object') return false;
  const g = value as Partial<GoalTasksResponse>;
  return (
    validUuid(g.goal_id) &&
    Array.isArray(g.tasks) &&
    g.tasks.length <= 32 &&
    g.tasks.every(
      (item) =>
        item &&
        typeof item === 'object' &&
        validId(item.task_id) &&
        (item.title === null || typeof item.title === 'string') &&
        ['pending', 'in_progress', 'done', 'missing'].includes(String(item.status)),
    )
  );
}

export function validNoteDetail(value: unknown): value is NoteDetail {
  if (!value || typeof value !== 'object') return false;
  const n = value as Partial<NoteDetail>;
  return (
    validId(n.note_id) &&
    typeof n.title === 'string' &&
    typeof n.content === 'string' &&
    typeof n.tags === 'string' &&
    validTime(n.created_at)
  );
}

export function validErasureRecord(value: unknown): value is ErasureRequestRecord {
  if (!value || typeof value !== 'object') return false;
  const r = value as Partial<ErasureRequestRecord>;
  return (
    validUuid(r.request_id) &&
    validUuid(r.subject_id) &&
    typeof r.status === 'string' &&
    validTime(r.requested_at)
  );
}
