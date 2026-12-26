import { labels } from '../lib/labels';
import { formatDate } from '../lib/time';
import type { GoalSummary } from '../lib/types';
import { pathId, validGoalReceipt } from '../lib/validators';
import type { ConsoleController } from '../state/useConsoleState';
import { PlanPanel } from './PlanPanel';
import { ReviewPanel } from './ReviewPanel';

export function GoalDetail({
  ctrl,
  focus,
}: {
  ctrl: ConsoleController;
  focus: GoalSummary | undefined;
}) {
  const disabled = ctrl.busy || !ctrl.trustedOrigin;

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
            <small>{focus.checks_left} checks left</small>
          </div>
          <progress max={focus.total} value={focus.done_count} aria-label="Completed tasks" />
          {focus.blocker && (
            <p className="warning">{labels[focus.blocker] || 'Check the task list.'}</p>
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
                      await ctrl.api('workflows/' + pathId(focus.run_id!) + '/advance', {});
                      await ctrl.refresh();
                      return 'Workflow checked.';
                    })
                  }
                >
                  Check next steps
                </button>
              ) : (
                <button
                  type="button"
                  disabled={disabled}
                  onClick={() => transition(focus, 'complete', 'Verify completion')}
                >
                  Verify completion
                </button>
              ))}
            {['active', 'paused'].includes(focus.state) && (
              <>
                <button
                  type="button"
                  disabled={disabled}
                  onClick={() =>
                    transition(
                      focus,
                      focus.state === 'active' ? 'pause' : 'resume',
                      focus.state === 'active' ? 'Pause goal' : 'Resume goal',
                    )
                  }
                >
                  {focus.state === 'active' ? 'Pause goal' : 'Resume goal'}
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
