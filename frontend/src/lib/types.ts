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

export interface Approval {
  approval_id: string;
  state: ApprovalState;
  operation: ApprovalOperation;
  ids: number[];
  status: TaskStatusValue | null;
  expires_at: string;
}

export interface ApprovalsResponse {
  approvals: Approval[];
}

export interface Review {
  review_id: string;
  goal_version: number;
  state: string;
  recommendation: string;
  tasks: { remaining: number };
  calendar: { deadline_conflicts: number };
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

export interface LegacyEvent {
  event_id: number;
  version: number;
  title: string;
  duration_minutes: number;
  wall_time: string;
}

export interface LegacyPage {
  events: LegacyEvent[];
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

export interface NoticeState {
  message: string;
  error: boolean;
}
