export type Role = 'viewer' | 'member' | 'admin' | 'owner';
export type GoalState = 'active' | 'paused' | 'completed' | 'cancelled' | 'failed';
export type ApprovalState = 'pending' | 'approved' | 'declined';
export type BookingState = 'pending' | 'approved' | 'declined';
export type TaskStatus = 'pending' | 'in_progress';
export type ApprovalOperation =
  | 'delete_task'
  | 'delete_tasks'
  | 'delete_note'
  | 'delete_notes'
  | 'delete_event'
  | 'delete_events'
  | 'update_task_status'
  | 'update_tasks_status';
export type TaskStatusValue = 'pending' | 'in_progress' | 'done';

export interface AuthResponse {
  subject_id: string;
  tenant_id: string;
  role: Role;
  id_token: string;
  refresh_token: string;
  expires_in: number;
}

export interface Account extends AuthResponse {
  until: number;
}

export interface Credentials {
  email: string;
  password: string;
  invitation_id?: string;
}

export interface GoalSummary {
  goal_id: string;
  run_id: string | null;
  version: number;
  outcome: string;
  state: GoalState;
  deadline: string;
  done_count: number;
  total: number;
  blocker: string | null;
  checks_left: number;
}

export interface OverviewResponse {
  goals: GoalSummary[];
  updated_at: string;
}

export interface TaskChoice {
  task_id: number;
  title: string;
  status: TaskStatus;
}

export interface TaskPage {
  tasks: TaskChoice[];
  next_before_id: number | null;
}

export interface StudyBinding {
  goal_id: string;
  task_id: number;
  version: number;
}

export interface Booking {
  booking_id: string;
  state: BookingState;
  event_id: number | null;
  start: string;
  timezone: string;
  duration_minutes: number;
  title: string;
  description: string;
  expires_at: string;
  study: StudyBinding | null;
}

export interface BookingsResponse {
  bookings: Booking[];
}

export interface TargetSummary {
  id: number;
  title?: string | null;
  kind?: 'task' | 'note' | 'event' | null;
}

export interface Approval {
  approval_id: string;
  state: ApprovalState;
  operation: ApprovalOperation;
  ids: number[];
  status: TaskStatusValue | null;
  expires_at: string;
  targets?: TargetSummary[];
}

export interface ApprovalsResponse {
  approvals: Approval[];
}

export interface GoalTaskItem {
  task_id: number;
  title: string | null;
  status: 'pending' | 'in_progress' | 'done' | 'missing';
}

export interface GoalTasksResponse {
  goal_id: string;
  tasks: GoalTaskItem[];
}

export interface NoteDetail {
  note_id: number;
  title: string;
  content: string;
  tags: string;
  created_at: string;
}

export interface Review {
  review_id: string;
  goal_version: number;
  state: string;
  recommendation: string | null;
  tasks: { remaining: number } | null;
  calendar: { deadline_conflicts: number } | null;
}

export interface PlanSlot {
  task_id: number;
  title: string;
  start: string;
  end: string;
}

export interface StudyPlan {
  goal_id: string;
  version: number;
  minutes_per_task: number;
  daily_limit: number;
  timezone: string;
  work_hours: string;
  horizon_end: string;
  blockers: string[];
  unscheduled_ids: number[];
  missing_ids: number[];
  slots: PlanSlot[];
}

export interface UnzonedEvent {
  event_id: number;
  version: number;
  title: string;
  duration_minutes: number;
  wall_time: string;
}

export interface UnzonedEventPage {
  events: UnzonedEvent[];
  next_before_id: number | null;
}

export interface GoalReceipt {
  goal_id: string;
  version: number;
  state: GoalState;
  outcome: string;
  deadline: string;
  source_request?: string;
  max_checks?: number;
  task_ids?: number[];
  error?: unknown;
}

export interface ChatTurn {
  id: number;
  prompt: string;
  reply: string;
}

export type WorkspaceTab = 'goals' | 'notes' | 'activity' | 'settings';
export type SettingsTab = 'general' | 'notifications' | 'calendar' | 'privacy' | 'admin';
export type ClockFormat = '12h' | '24h';
export type HttpMethod = 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE';

export type WatchSource = 'task' | 'calendar';

export interface WatchSettings {
  source: WatchSource;
  timezone: string;
  muted: boolean;
  quiet_start: string | null;
  quiet_end: string | null;
}

export interface WatchSettingsResponse {
  subscriptions: WatchSettings[];
}

export interface WatchNotification {
  activity_event_id: number;
  entity_id: number;
  kind: 'task_completed' | 'event_scheduled' | 'event_deleted';
  source: WatchSource;
  received_at: string;
  delivered_at: string;
  event_id?: number;
}

export interface WatchInboxResponse {
  notifications: WatchNotification[];
}

export interface SearchMatch {
  note_id: number;
  title: string;
  excerpt: string;
  created_at: string;
  score: number;
  source: 'lexical' | 'semantic' | 'hybrid';
}

export interface SearchResponse {
  matches: SearchMatch[];
}

export type MemoryTopic = 'timezone' | 'language' | 'time_format' | 'work_hours';

export interface MemoryRecord {
  topic: MemoryTopic;
  value: string;
  version: number;
  kind: 'fact' | 'preference' | 'observation' | 'inference';
  source: 'user_confirmed' | 'user_observations';
  evidence_days: string[];
  updated_at: string;
  expires_at: string;
}

export interface MemoriesResponse {
  memories: MemoryRecord[];
}

export type SkillName = 'learning-sequence/v1' | 'parallel-review/v1';

export interface SkillTemplate {
  skill: SkillName;
  description: string;
}

export interface SkillsResponse {
  templates: SkillTemplate[];
}

export interface WorkflowStep {
  task_id: number;
  depends_on: number[];
  title?: string | null;
  position?: number;
  state?: 'pending' | 'running' | 'waiting' | 'completed' | 'failed' | 'cancelled';
  attempts?: number;
  next_check_at?: string | null;
}

export interface WorkflowRun {
  run_id: string;
  goal_id: string;
  definition?: string;
  state: 'active' | 'paused' | 'completed' | 'failed' | 'cancelled';
  version: number;
  max_parallel?: number;
  max_attempts?: number;
  batches_used?: number;
  retries?: number;
  failure_reason?: string | null;
  updated_at?: string;
  steps: WorkflowStep[];
  skill?: SkillName;
}

export interface TenantMember {
  subject_id: string;
  external_subject: string;
  role: Role;
  status: string;
  created_at: string;
  updated_at: string;
}

export interface MembersResponse {
  members: TenantMember[];
}

export interface IssuedInvitation {
  invitation_id: string;
  expires_at: string;
  role: Role;
}

export interface PendingInvitation {
  invitation_id: string;
  target: string;
  role: Role;
  actor: string;
  created_at: string;
  expires_at: string;
}

export interface InvitationsResponse {
  invitations: PendingInvitation[];
}

export interface ErasureRequestRecord {
  request_id: string;
  subject_id: string;
  status: string;
  requested_at: string;
  completed_at?: string | null;
  failure_code?: string | null;
}

export interface ErasureRequestsResponse {
  requests: ErasureRequestRecord[];
}

export interface SessionSummary {
  id: string;
  lastUpdateTime?: number;
}

export interface SessionEventPart {
  text?: string;
  thought?: boolean;
}

export interface SessionEvent {
  content?: {
    role?: string;
    parts?: SessionEventPart[];
  };
  partial?: boolean;
  errorCode?: string;
  error_code?: string;
  errorMessage?: string;
  error_message?: string;
}

export interface SessionDetail extends SessionSummary {
  events?: SessionEvent[];
}

export interface GoalNotification {
  version: number;
  kind: 'progress' | 'blocked' | 'completed' | 'failed';
  done_count: number;
  created_at: string;
}

export interface GoalDetailRecord {
  goal_id: string;
  run_id?: string | null;
  version: number;
  outcome: string;
  source_request: string;
  state: GoalState;
  deadline: string;
  task_ids: number[];
  done_ids: number[];
  done_count: number;
  blocker: string | null;
  failure_reason: string | null;
  check_interval_seconds: number;
  max_checks: number;
  checks_used: number;
  approval_id: string | null;
  approval_task_id: number | null;
  approval_expires_at: string | null;
  next_action: string | null;
  notifications: GoalNotification[];
}

export interface CreateTaskItem {
  operation: 'create_task';
  args: {
    title: string;
    description: string;
    priority: 'low' | 'medium' | 'high';
    due_date: string;
    due_at: string;
  };
}

export interface CreateNoteItem {
  operation: 'create_note';
  args: {
    title: string;
    content: string;
    tags: string;
  };
}

export type CreateBatchItem = CreateTaskItem | CreateNoteItem;

export interface BatchCreationResultItem {
  operation: 'create_task' | 'create_note';
  id: number;
}

export interface BatchCreationReceipt {
  items: BatchCreationResultItem[];
  replayed: boolean;
}

