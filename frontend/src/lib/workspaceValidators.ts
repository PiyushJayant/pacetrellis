import { validZone } from './time';
import type {
  BatchCreationReceipt,
  ChatTurn,
  ErasureRequestRecord,
  GoalDetailRecord,
  GoalNotification,
  GoalTasksResponse,
  IssuedInvitation,
  MemoryRecord,
  MemoryTopic,
  NoteDetail,
  PendingInvitation,
  Role,
  SearchMatch,
  SessionDetail,
  SessionEvent,
  SessionSummary,
  SkillTemplate,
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
    validTime(n.delivered_at)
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
    ['fact', 'preference', 'observation', 'inference'].includes(String(m.kind)) &&
    ['user_confirmed', 'user_observations'].includes(String(m.source)) &&
    Array.isArray(m.evidence_days) &&
    m.evidence_days.every((day) => typeof day === 'string') &&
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
  if (
    !validUuid(w.run_id) ||
    !validUuid(w.goal_id) ||
    !validId(w.version) ||
    !['active', 'paused', 'completed', 'failed', 'cancelled'].includes(String(w.state)) ||
    !Array.isArray(w.steps) ||
    w.steps.length < 1 ||
    w.steps.length > 32
  ) {
    return false;
  }
  const seen = new Set<number>();
  return w.steps.every((step) => {
    if (
      !step ||
      typeof step !== 'object' ||
      !validId(step.task_id) ||
      seen.has(step.task_id) ||
      !Array.isArray(step.depends_on) ||
      !step.depends_on.every(validId) ||
      !(
        step.title === undefined ||
        step.title === null ||
        (typeof step.title === 'string' && step.title.length <= 180)
      )
    ) {
      return false;
    }
    seen.add(step.task_id);
    return true;
  });
}

export function validTenantMember(value: unknown): value is TenantMember {
  if (!value || typeof value !== 'object') return false;
  const m = value as Partial<TenantMember>;
  return (
    validUuid(m.subject_id) &&
    typeof m.external_subject === 'string' &&
    ROLES.includes(m.role as Role) &&
    (m.status === 'active' || m.status === 'revoked')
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

export { validTargetSummary } from './validators';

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
        (item.title === null || (typeof item.title === 'string' && item.title.length <= 180)) &&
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
    n.title.length <= 256 &&
    typeof n.content === 'string' &&
    n.content.length <= 65536 &&
    typeof n.tags === 'string' &&
    n.tags.length <= 1024 &&
    validTime(n.created_at)
  );
}

export function validErasureRecord(value: unknown): value is ErasureRequestRecord {
  if (!value || typeof value !== 'object') return false;
  const r = value as Partial<ErasureRequestRecord>;
  return (
    validUuid(r.request_id) &&
    validUuid(r.subject_id) &&
    ['pending', 'processing', 'completed', 'failed'].includes(String(r.status)) &&
    validTime(r.requested_at)
  );
}

const SESSION_ID_RE = /^[A-Za-z0-9_-]{1,128}$/;

export function validSessionSummary(value: unknown): value is SessionSummary {
  if (!value || typeof value !== 'object') return false;
  const s = value as Partial<SessionSummary>;
  return (
    typeof s.id === 'string' &&
    SESSION_ID_RE.test(s.id) &&
    (s.lastUpdateTime === undefined ||
      (typeof s.lastUpdateTime === 'number' && Number.isFinite(s.lastUpdateTime) && s.lastUpdateTime >= 0))
  );
}

export function validSessionList(value: unknown): value is SessionSummary[] {
  if (!Array.isArray(value) || value.length > 100) return false;
  const seen = new Set<string>();
  return value.every((entry) => {
    if (!validSessionSummary(entry) || seen.has(entry.id)) return false;
    seen.add(entry.id);
    return true;
  });
}

export function validSessionDetail(value: unknown, expectedId: string): value is SessionDetail {
  if (!validSessionSummary(value) || value.id !== expectedId) return false;
  const events = (value as SessionDetail).events;
  return events === undefined || (Array.isArray(events) && events.length <= 256);
}

export function extractChatTurns(events: ReadonlyArray<SessionEvent> | undefined): ChatTurn[] {
  if (!events?.length) return [];
  const turns: ChatTurn[] = [];
  let pendingPrompt: string | null = null;
  let seq = 0;

  for (const event of events) {
    if (!event || typeof event !== 'object' || event.partial) continue;
    const role = event.content?.role;
    const parts = Array.isArray(event.content?.parts) ? event.content.parts : [];
    const text = parts
      .filter((part) => part && typeof part === 'object' && !part.thought && typeof part.text === 'string')
      .map((part) => part.text as string)
      .join('')
      .trim();

    if (role === 'user') {
      if (text) pendingPrompt = text;
      continue;
    }

    const code = event.errorCode ?? event.error_code;
    const hasError = Boolean(code || event.errorMessage || event.error_message);
    if (hasError && pendingPrompt !== null) {
      turns.push({
        id: ++seq,
        prompt: pendingPrompt,
        reply: 'This reply is unavailable. Please try asking again.',
      });
      pendingPrompt = null;
      continue;
    }

    if (role === 'model' && text) {
      if (pendingPrompt !== null) {
        turns.push({ id: ++seq, prompt: pendingPrompt, reply: text });
        pendingPrompt = null;
      } else {
        turns.push({ id: ++seq, prompt: '', reply: text });
      }
    }
  }
  return turns;
}

function validGoalNotification(value: unknown): value is GoalNotification {
  if (!value || typeof value !== 'object') return false;
  const n = value as Partial<GoalNotification>;
  return (
    validId(n.version) &&
    ['progress', 'blocked', 'completed', 'failed'].includes(String(n.kind)) &&
    typeof n.done_count === 'number' &&
    Number.isSafeInteger(n.done_count) &&
    n.done_count >= 0 &&
    validTime(n.created_at)
  );
}

export function validGoalDetail(value: unknown, expectedGoalId: string): value is GoalDetailRecord {
  if (!value || typeof value !== 'object') return false;
  const g = value as Partial<GoalDetailRecord>;
  if (
    g.goal_id !== expectedGoalId ||
    !validUuid(g.goal_id) ||
    !validId(g.version) ||
    typeof g.outcome !== 'string' ||
    !g.outcome.trim() ||
    typeof g.source_request !== 'string' ||
    !['active', 'paused', 'completed', 'cancelled', 'failed'].includes(String(g.state)) ||
    !validTime(g.deadline) ||
    !Array.isArray(g.task_ids) ||
    g.task_ids.length < 1 ||
    g.task_ids.length > 32 ||
    !g.task_ids.every(validId) ||
    !Array.isArray(g.done_ids) ||
    g.done_ids.length > 32 ||
    !g.done_ids.every(validId) ||
    typeof g.done_count !== 'number' ||
    !Number.isSafeInteger(g.done_count) ||
    g.done_count < 0 ||
    typeof g.check_interval_seconds !== 'number' ||
    !Number.isInteger(g.check_interval_seconds) ||
    g.check_interval_seconds < 60 ||
    g.check_interval_seconds > 86400 ||
    typeof g.max_checks !== 'number' ||
    !Number.isInteger(g.max_checks) ||
    g.max_checks < 1 ||
    g.max_checks > 1000 ||
    typeof g.checks_used !== 'number' ||
    !Number.isInteger(g.checks_used) ||
    g.checks_used < 0 ||
    g.checks_used > g.max_checks ||
    !Array.isArray(g.notifications) ||
    g.notifications.length > 25 ||
    !g.notifications.every(validGoalNotification)
  ) {
    return false;
  }
  if (g.approval_id !== null && !validUuid(g.approval_id)) return false;
  if (g.approval_task_id !== null && !validId(g.approval_task_id)) return false;
  if (g.approval_expires_at !== null && !validTime(g.approval_expires_at)) return false;
  if (g.failure_reason !== null && typeof g.failure_reason !== 'string') return false;
  if (g.blocker !== null && typeof g.blocker !== 'string') return false;
  return true;
}

export function validBatchReceipt(
  value: unknown,
  expectedOps: ReadonlyArray<'create_task' | 'create_note'>,
): value is BatchCreationReceipt {
  if (!value || typeof value !== 'object') return false;
  const r = value as Partial<BatchCreationReceipt>;
  if (typeof r.replayed !== 'boolean' || !Array.isArray(r.items)) return false;
  if (r.items.length !== expectedOps.length) return false;
  const seen = new Set<string>();
  return r.items.every((item, idx) => {
    if (!item || typeof item !== 'object') return false;
    if (item.operation !== expectedOps[idx] || !validId(item.id)) return false;
    const key = `${item.operation}:${item.id}`;
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  });
}

export function validWorkflowDraft(
  steps: ReadonlyArray<{ task_id: number; depends_on: ReadonlyArray<number> }>,
): string | null {
  if (steps.length < 1 || steps.length > 32) {
    return 'Include between 1 and 32 workflow steps.';
  }
  const ids = new Set<number>();
  for (const step of steps) {
    if (!validId(step.task_id) || ids.has(step.task_id)) {
      return 'Each task may appear only once with a valid ID.';
    }
    ids.add(step.task_id);
  }
  const inDegree = new Map<number, number>();
  const children = new Map<number, number[]>();
  for (const step of steps) {
    const parents = new Set<number>();
    for (const parent of step.depends_on) {
      if (!validId(parent) || !ids.has(parent) || parent === step.task_id || parents.has(parent)) {
        return 'Dependencies must reference distinct other tasks in this workflow.';
      }
      parents.add(parent);
      const list = children.get(parent) ?? [];
      list.push(step.task_id);
      children.set(parent, list);
    }
    inDegree.set(step.task_id, parents.size);
  }
  const queue: number[] = [];
  for (const [id, deg] of inDegree) {
    if (deg === 0) queue.push(id);
  }
  let visited = 0;
  while (queue.length > 0) {
    const node = queue.shift()!;
    visited += 1;
    for (const child of children.get(node) ?? []) {
      const next = (inDegree.get(child) ?? 0) - 1;
      inDegree.set(child, next);
      if (next === 0) queue.push(child);
    }
  }
  return visited === steps.length ? null : 'Task dependencies contain a cycle.';
}

