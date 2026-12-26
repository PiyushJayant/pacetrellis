import { labels } from '../lib/labels';
import type { GoalSummary, Review } from '../lib/types';
import { pathId } from '../lib/validators';
import type { ConsoleController } from '../state/useConsoleState';

export function ReviewPanel({ ctrl, goal }: { ctrl: ConsoleController; goal: GoalSummary }) {
  const disabled = ctrl.busy || !ctrl.trustedOrigin;
  const r = ctrl.reviews.get(goal.goal_id);
  const pending = Boolean(r && ['pending', 'running'].includes(r.state));

  return (
    <div className="tools">
      <h3>Progress review</h3>
      {!r ? (
        <p>Compare unfinished tasks with upcoming calendar conflicts.</p>
      ) : r.state === 'completed' && r.goal_version === goal.version ? (
        <>
          <p>{labels[r.recommendation]}</p>
          <p>
            {r.tasks.remaining} tasks remaining. {r.calendar.deadline_conflicts} calendar conflicts
            near the deadline.
          </p>
        </>
      ) : (
        <p>
          {pending
            ? 'Review in progress. Check again in 30 seconds.'
            : 'Review ' + (r.goal_version === goal.version ? r.state : 'out of date') + '.'}
        </p>
      )}
      <div className="row">
        <button
          type="button"
          className="primary"
          disabled={disabled}
          onClick={() =>
            void ctrl.action(async () => {
              const review =
                pending && r
                  ? r
                  : await ctrl.api<Review>('reviews', { goal_id: goal.goal_id }, true);
              ctrl.setReview(goal.goal_id, review);
              const result = await ctrl.api<Review>(
                'reviews/' + pathId(review.review_id) + '/advance',
                {},
              );
              ctrl.setReview(goal.goal_id, result);
              return 'Review ' + result.state + '.';
            })
          }
        >
          {pending ? 'Check review' : 'Run review'}
        </button>
        {pending && r && (
          <button
            type="button"
            disabled={disabled}
            onClick={() =>
              void ctrl.action(async () => {
                const result = await ctrl.api<Review>(
                  'reviews/' + pathId(r.review_id) + '/cancel',
                  {},
                );
                ctrl.setReview(goal.goal_id, result);
                return 'Review cancelled.';
              })
            }
          >
            Cancel review
          </button>
        )}
      </div>
    </div>
  );
}
