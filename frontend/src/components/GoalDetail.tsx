import { type FormEvent, useState } from 'react';
import { formatFailureReason, labels } from '../lib/labels';
import { formatDate, validateLocalDeadline } from '../lib/time';
import type {
  GoalDetailRecord,
  GoalReceipt,
  GoalSummary,
  GoalTaskItem,
  GoalTasksResponse,
  WorkflowRun,
} from '../lib/types';
import { pathId, validGoalReceipt } from '../lib/validators';
import { validGoalDetail, validGoalTasks, validWorkflowRun } from '../lib/workspaceValidators';
import type { ConsoleController } from '../state/useConsoleState';
import {
  AlertTriangleIcon,
  ArrowRightIcon,
  CheckIcon,
  ListChecksIcon,
  PauseIcon,
  PlayIcon,
} from './Icons';
import { PlanPanel } from './PlanPanel';
import { ReviewPanel } from './ReviewPanel';
import { WorkflowPanel } from './WorkflowPanel';

const TASK_BADGE: Record<GoalTaskItem['status'], { label: string; className: string }> = {
  done: { label: 'Completed', className: 'badge' },
  in_progress: { label: 'In progress', className: 'badge badge-warn' },
  pending: { label: 'Pending', className: 'badge badge-muted' },
  missing: { label: 'Missing task', className: 'badge badge-danger' },
};

function formatInterval(seconds: number): string {
  if (seconds % 3600 === 0) {
    const hrs = seconds / 3600;
    return hrs === 1 ? 'Every hour' : `Every ${hrs} hours`;
  }
  if (seconds % 60 === 0) {
    const mins = seconds / 60;
    return mins === 1 ? 'Every minute' : `Every ${mins} min`;
  }
  return `Every ${seconds}s`;
}

function localInputValue(iso: string): string {
  const date = new Date(iso);
  if (!Number.isFinite(date.getTime())) return '';
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

export function GoalDetail({
  ctrl,
  focus,
}: {
  ctrl: ConsoleController;
  focus: GoalSummary | undefined;
}) {
  const disabled = ctrl.busy || !ctrl.trustedOrigin;
  const [editError, setEditError] = useState('');
  const loadedTasks = focus ? ctrl.goalTasks.get(focus.goal_id) : undefined;
  const loadedDetail = focus ? ctrl.goalDetails.get(focus.goal_id) : undefined;
  const currentDetail =
    focus && loadedDetail && loadedDetail.goal_id === focus.goal_id ? loadedDetail : undefined;
  const isClosed = focus ? ['completed', 'cancelled'].includes(focus.state) : false;

  const hasActiveApproval = Boolean(
    currentDetail &&
      currentDetail.approval_id &&
      currentDetail.approval_task_id &&
      currentDetail.approval_expires_at &&
      Date.parse(currentDetail.approval_expires_at) > Date.now(),
  );

  const transition = (
    goal: GoalSummary,
    command: 'pause' | 'resume' | 'cancel' | 'complete',
    label: string,
  ) => {
    const states = {
      pause: 'paused',
      resume: 'active',
      cancel: 'cancelled',
      complete: 'completed',
    } as const;
    ctrl.confirmChange(label + '?', goal.outcome, label, async () => {
      await ctrl.api(
        'task-goals/' + pathId(goal.goal_id) + '/commands',
        { action: command, version: goal.version },
        true,
        (result) =>
          validGoalReceipt(result, goal, states[command], goal.version + 1) &&
          result.goal_id === goal.goal_id,
      );
      ctrl.refs.decisionDialogRef.current?.close();
      ctrl.deleteReview(goal.goal_id);
      await ctrl.refresh(goal.goal_id);
      return 'Goal updated.';
    });
  };

  const fetchDetail = async (goalId: string) => {
    const detail = await ctrl.api<GoalDetailRecord>(
      'task-goals/' + pathId(goalId),
      undefined,
      false,
      (res) => validGoalDetail(res, goalId),
    );
    ctrl.setGoalDetail(goalId, detail);
    return detail;
  };

  const loadDetail = (goal: GoalSummary) => {
    void ctrl.action(async () => {
      await fetchDetail(goal.goal_id);
      return 'Goal details loaded.';
    });
  };

  const loadTasks = (goal: GoalSummary) => {
    void ctrl.action(async () => {
      const response = await ctrl.api<GoalTasksResponse>(
        'console/goals/' + pathId(goal.goal_id) + '/tasks',
        undefined,
        false,
        (res) => validGoalTasks(res) && res.goal_id === goal.goal_id,
      );
      ctrl.setGoalTasks(goal.goal_id, response.tasks);
      return response.tasks.length
        ? `Loaded ${response.tasks.length} task${response.tasks.length === 1 ? '' : 's'}.`
        : 'No tasks linked to this goal.';
    });
  };

  const proposeTaskDone = (goal: GoalSummary, task: GoalTaskItem) => {
    const version = currentDetail?.version ?? goal.version;
    ctrl.confirmChange(
      'Propose task completion?',
      `Request completion review for ${task.title ? `"${task.title}"` : `Task #${task.task_id}`} in "${goal.outcome}".`,
      'Propose done',
      async () => {
        const result = await ctrl.api<GoalDetailRecord>(
          'task-goals/' + pathId(goal.goal_id) + '/commands',
          { action: 'propose', version, task_id: task.task_id },
          true,
          (res) => validGoalReceipt(res, goal, goal.state, version + 1),
        );
        ctrl.refs.decisionDialogRef.current?.close();
        await ctrl.refresh(goal.goal_id);
        if (validGoalDetail(result, goal.goal_id)) {
          ctrl.setGoalDetail(goal.goal_id, result);
        } else {
          await fetchDetail(goal.goal_id);
        }
        return 'Task completion proposal created.';
      },
    );
  };

  const approveTaskDone = (goal: GoalSummary, detail: GoalDetailRecord) => {
    if (!detail.approval_id || !detail.approval_task_id) return;
    const approvalId = detail.approval_id;
    const taskId = detail.approval_task_id;
    ctrl.confirmChange(
      'Confirm task completion?',
      `Mark Task #${taskId} done for "${goal.outcome}".`,
      'Mark task done',
      async () => {
        await ctrl.api<GoalReceipt>(
          'task-goals/' + pathId(goal.goal_id) + '/commands',
          {
            action: 'approve',
            version: detail.version,
            task_id: taskId,
            approval_id: approvalId,
            confirmation: 'MARK_TASK_DONE',
          },
          true,
          (res) => validGoalReceipt(res, goal, goal.state, detail.version + 1),
        );
        ctrl.refs.decisionDialogRef.current?.close();
        ctrl.deleteReview(goal.goal_id);
        await ctrl.refresh(goal.goal_id);
        return `Task #${taskId} marked done.`;
      },
    );
  };

  const submitUpdate = (goal: GoalSummary, event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setEditError('');
    const form = new FormData(event.currentTarget);
    const outcome = String(form.get('outcome') ?? '').trim();
    const rawDeadline = String(form.get('deadline') ?? '').trim();
    if (!outcome || outcome.length > 500 || outcome.includes('\0')) {
      setEditError('Enter a goal outcome between 1 and 500 characters.');
      return;
    }
    const checked = validateLocalDeadline(rawDeadline);
    if (!checked.ok) {
      setEditError(
        checked.reason === 'missing'
          ? 'Choose a deadline that exists in your browser time zone.'
          : 'That time occurs twice in your browser time zone. Choose a different deadline.',
      );
      return;
    }
    const version = currentDetail?.version ?? goal.version;
    void ctrl.action(async () => {
      await ctrl.api<GoalReceipt>(
        'task-goals/' + pathId(goal.goal_id) + '/commands',
        { action: 'update', version, outcome, deadline: checked.iso },
        true,
        (res) =>
          validGoalReceipt(
            res,
            { outcome, deadline: checked.iso },
            goal.state,
            version + 1,
          ),
      );
      ctrl.deleteReview(goal.goal_id);
      await ctrl.refresh(goal.goal_id);
      return 'Goal updated.';
    });
  };

  return (
    <article ref={ctrl.refs.detailRef} id="detail" aria-label="Goal details" tabIndex={-1}>
      {!ctrl.signedIn ? null : !focus ? (
        <>
          <h2>{ctrl.goals.length ? 'No goals in this view' : 'Start with a goal'}</h2>
          <p>
            {ctrl.goals.length
              ? 'Select another goal filter.'
              : 'Create a goal from the tasks you own to review progress and plan your time.'}
          </p>
        </>
      ) : (
        <>
          <div className="between">
            <span className="state">{focus.state}</span>
            <small>Due {formatDate(focus.deadline)}</small>
          </div>
          <h2>{focus.outcome}</h2>
          <div className="between">
            <strong>
              {focus.done_count} of {focus.total} tasks done
            </strong>
            {!isClosed && <small>{focus.checks_left} checks left</small>}
          </div>
          <progress max={focus.total} value={focus.done_count} aria-label="Completed tasks" />
          {focus.blocker && (
            <div className="warning-row">
              <p className="warning inline-icon-text">
                <AlertTriangleIcon />
                <span>{labels[focus.blocker] || 'Check the task list.'}</span>
              </p>
              {focus.blocker === 'missing_task' && (
                <button
                  type="button"
                  className="plain link-btn icon-btn"
                  disabled={disabled}
                  onClick={() => loadTasks(focus)}
                >
                  <span>Inspect tasks</span>
                  <ArrowRightIcon />
                </button>
              )}
            </div>
          )}
          <div className="row">
            {focus.state === 'active' &&
              (focus.run_id ? (
                <button
                  type="button"
                  className="primary"
                  disabled={disabled}
                  onClick={() =>
                    void ctrl.action(async () => {
                      const runId = focus.run_id!;
                      const advanced = await ctrl.api<WorkflowRun>(
                        'workflows/' + pathId(runId) + '/advance',
                        {},
                        false,
                        (res) => validWorkflowRun(res) && res.run_id === runId,
                      );
                      await ctrl.refresh(focus.goal_id);
                      ctrl.setWorkflowRun(advanced);
                      return 'Workflow checked.';
                    })
                  }
                >
                  Check next steps
                </button>
              ) : (
                <button
                  type="button"
                  className="icon-btn"
                  disabled={disabled}
                  onClick={() => transition(focus, 'complete', 'Verify completion')}
                >
                  <CheckIcon />
                  <span>Verify completion</span>
                </button>
              ))}
            {['active', 'paused'].includes(focus.state) && (
              <>
                <button
                  type="button"
                  className="icon-only"
                  aria-label={focus.state === 'active' ? 'Pause goal' : 'Resume goal'}
                  disabled={
                    disabled ||
                    (focus.state === 'paused' &&
                      Boolean(focus.run_id) &&
                      ctrl.workflowRuns.get(focus.run_id!)?.state === 'failed')
                  }
                  title={
                    focus.state === 'paused' &&
                    Boolean(focus.run_id) &&
                    ctrl.workflowRuns.get(focus.run_id!)?.state === 'failed'
                      ? 'Retry the failed workflow below to resume this goal.'
                      : focus.state === 'active'
                        ? 'Pause goal'
                        : 'Resume goal'
                  }
                  onClick={() =>
                    transition(
                      focus,
                      focus.state === 'active' ? 'pause' : 'resume',
                      focus.state === 'active' ? 'Pause goal' : 'Resume goal',
                    )
                  }
                >
                  {focus.state === 'active' ? <PauseIcon /> : <PlayIcon />}
                </button>
                <button
                  type="button"
                  className="plain danger"
                  disabled={disabled}
                  onClick={() => transition(focus, 'cancel', 'Cancel goal')}
                >
                  Cancel goal
                </button>
              </>
            )}
          </div>
          <div className="tools">
            <div className="between">
              <h3>Goal details</h3>
              <button type="button" disabled={disabled} onClick={() => loadDetail(focus)}>
                {currentDetail ? 'Refresh details' : 'Load details'}
              </button>
            </div>
            {!currentDetail ? (
              <p>Inspect source request, check schedule, failure reason, and goal history.</p>
            ) : (
              <div className="panel-stack">
                <dl className="meta-list">
                  <div>
                    <dt>Source request</dt>
                    <dd>
                      <bdi>{currentDetail.source_request}</bdi>
                    </dd>
                  </div>
                  <div>
                    <dt>Check budget</dt>
                    <dd>
                      {currentDetail.checks_used} of {currentDetail.max_checks} used ·{' '}
                      {formatInterval(currentDetail.check_interval_seconds)}
                    </dd>
                  </div>
                </dl>
                {currentDetail.failure_reason && (
                  <p className="warning">
                    Failure: {formatFailureReason(currentDetail.failure_reason)}
                  </p>
                )}
                {hasActiveApproval && currentDetail.approval_task_id && (
                  <div className="subcard">
                    <div className="between">
                      <strong>Pending completion: Task #{currentDetail.approval_task_id}</strong>
                      <button
                        type="button"
                        className="primary"
                        disabled={disabled}
                        onClick={() => approveTaskDone(focus, currentDetail)}
                      >
                        Mark task done
                      </button>
                    </div>
                    {currentDetail.approval_expires_at && (
                      <small>Expires {formatDate(currentDetail.approval_expires_at)}</small>
                    )}
                  </div>
                )}
                {currentDetail.notifications.length > 0 && (
                  <div>
                    <h4>Recent goal notices</h4>
                    <ul className="data-list" aria-label="Goal notifications">
                      {currentDetail.notifications.map((notice) => (
                        <li key={notice.version} className="data-item">
                          <div className="between">
                            <span
                              className={
                                notice.kind === 'failed'
                                  ? 'badge badge-danger'
                                  : notice.kind === 'blocked'
                                    ? 'badge badge-warn'
                                    : 'badge'
                              }
                            >
                              {notice.kind}
                            </span>
                            <small>{formatDate(notice.created_at)}</small>
                          </div>
                          <small>
                            Revision {notice.version} · {notice.done_count} done
                          </small>
                        </li>
                      ))}
                    </ul>
                  </div>
                )}
                {['active', 'paused'].includes(focus.state) && (
                  <details className="disclosure">
                    <summary>Edit goal</summary>
                    <form
                      key={`${focus.goal_id}:${currentDetail.version}`}
                      onSubmit={(event) => submitUpdate(focus, event)}
                    >
                      <label htmlFor={`edit-outcome-${focus.goal_id}`}>Outcome</label>
                      <textarea
                        id={`edit-outcome-${focus.goal_id}`}
                        name="outcome"
                        rows={2}
                        maxLength={500}
                        defaultValue={currentDetail.outcome}
                        required
                        disabled={disabled}
                      />
                      <label htmlFor={`edit-deadline-${focus.goal_id}`}>
                        Deadline ({ctrl.deadlineZone || 'local zone'})
                      </label>
                      <input
                        id={`edit-deadline-${focus.goal_id}`}
                        name="deadline"
                        type="datetime-local"
                        defaultValue={localInputValue(currentDetail.deadline)}
                        required
                        disabled={disabled}
                      />
                      {editError && (
                        <p className="warning" role="alert">
                          {editError}
                        </p>
                      )}
                      <div className="row">
                        <button type="submit" className="primary" disabled={disabled}>
                          Save changes
                        </button>
                      </div>
                    </form>
                  </details>
                )}
              </div>
            )}
          </div>
          <div className="tools">
            <div className="between">
              <h3 className="inline-icon-text">
                <ListChecksIcon />
                <span>Tasks</span>
              </h3>
              <button type="button" disabled={disabled} onClick={() => loadTasks(focus)}>
                {loadedTasks ? 'Refresh tasks' : 'Load tasks'}
              </button>
            </div>
            {!loadedTasks ? (
              <p>Inspect the titles and current status of tasks in this goal.</p>
            ) : !loadedTasks.length ? (
              <p>No tasks linked to this goal.</p>
            ) : (
              <ul className="data-list" aria-label="Goal tasks">
                {loadedTasks.map((task) => {
                  const badge = TASK_BADGE[task.status];
                  const canPropose =
                    focus.state === 'active' &&
                    task.status !== 'done' &&
                    task.status !== 'missing' &&
                    !hasActiveApproval;
                  return (
                    <li key={task.task_id} className="data-item">
                      <div className="between">
                        <strong>
                          {task.title ? (
                            <bdi>{task.title}</bdi>
                          ) : (
                            `Task #${task.task_id}`
                          )}
                        </strong>
                        <span className={badge.className}>{badge.label}</span>
                      </div>
                      <div className="between">
                        <small>Task #{task.task_id}</small>
                        {canPropose && (
                          <button
                            type="button"
                            className="plain"
                            disabled={disabled}
                            onClick={() => proposeTaskDone(focus, task)}
                          >
                            Propose done
                          </button>
                        )}
                      </div>
                    </li>
                  );
                })}
              </ul>
            )}
          </div>
          {(focus.run_id || focus.state === 'active') && <WorkflowPanel ctrl={ctrl} goal={focus} />}
          {focus.state === 'active' && (
            <>
              <ReviewPanel ctrl={ctrl} goal={focus} />
              <PlanPanel ctrl={ctrl} goal={focus} />
            </>
          )}
        </>
      )}
    </article>
  );
}

