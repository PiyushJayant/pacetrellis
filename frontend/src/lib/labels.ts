import type { ApprovalOperation, TaskStatusValue } from './types';

export const labels: Record<string, string> = {
  missing_task: 'A task in this goal is missing.',
  overdue: 'The deadline has passed.',
  check_budget_exhausted: 'No checks remain for this goal.',
  inspect_missing: 'Check for missing tasks before planning another session.',
  verify_completion: 'All tasks appear done. Verify completion to close the goal.',
  reschedule: 'Check the deadline and calendar conflicts before scheduling.',
  split_work: 'Break the remaining work into shorter sessions.',
  continue: 'Continue with the next unfinished task.',
};

export const approvalLabels: Record<ApprovalOperation, string> = {
  delete_task: 'Delete task',
  delete_tasks: 'Delete tasks',
  delete_note: 'Delete note',
  delete_notes: 'Delete notes',
  delete_event: 'Delete event',
  delete_events: 'Delete events',
  update_task_status: 'Set task status',
  update_tasks_status: 'Set status for selected tasks',
};

export const statusLabels: Record<TaskStatusValue, string> = {
  pending: 'Pending',
  in_progress: 'In progress',
  done: 'Completed',
};

export function formatFailureReason(reason: string): string {
  if (reason === 'budget_exhausted') return 'check budget exhausted';
  if (reason === 'worker_timeout') return 'worker timed out';
  return reason.replaceAll('_', ' ');
}

