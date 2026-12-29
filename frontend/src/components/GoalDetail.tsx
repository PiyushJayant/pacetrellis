import { labels } from '../lib/labels';
import { formatDate } from '../lib/time';
import type { GoalSummary, GoalTaskItem, GoalTasksResponse, WorkflowRun } from '../lib/types';
import { pathId, validGoalReceipt } from '../lib/validators';
import { validGoalTasks, validWorkflowRun } from '../lib/workspaceValidators';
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

export function GoalDetail({
  ctrl,
  focus,
}: {
  ctrl: ConsoleController;
  focus: GoalSummary | undefined;
}) {
  const disabled = ctrl.busy || !ctrl.trustedOrigin;
  const loadedTasks = focus ? ctrl.goalTasks.get(focus.goal_id) : undefined;
  const isClosed = focus ? ['completed', 'cancelled'].includes(focus.state) : false;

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
      await ctrl.refresh();
      return 'Goal updated.';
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
                  className="icon-btn"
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
                      : undefined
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
                  <span>{focus.state === 'active' ? 'Pause goal' : 'Resume goal'}</span>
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
                      <small>Task #{task.task_id}</small>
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
