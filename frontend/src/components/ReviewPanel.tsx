import { labels } from '../lib/labels';
import type { GoalSummary, Review } from '../lib/types';
import { pathId, validId, validUuid } from '../lib/validators';
import type { ConsoleController } from '../state/useConsoleState';

function validReview(value: unknown, expectedReviewId?: string): value is Review {
  if (!value || typeof value !== 'object') return false;
  const r = value as Partial<Review>;
  return (
    validUuid(r.review_id) &&
    (!expectedReviewId || r.review_id === expectedReviewId) &&
    validId(r.goal_version) &&
    ['pending', 'running', 'completed', 'failed', 'cancelled'].includes(String(r.state)) &&
    (r.recommendation === null || typeof r.recommendation === 'string') &&
    (r.tasks === null ||
      (typeof r.tasks === 'object' &&
        Number.isInteger(r.tasks.remaining) &&
        r.tasks.remaining >= 0)) &&
    (r.calendar === null ||
      (typeof r.calendar === 'object' &&
        Number.isInteger(r.calendar.deadline_conflicts) &&
        r.calendar.deadline_conflicts >= 0))
  );
}

export function ReviewPanel({ ctrl, goal }: { ctrl: ConsoleController; goal: GoalSummary }) {
  const disabled = ctrl.busy || !ctrl.trustedOrigin;
  const r = ctrl.reviews.get(goal.goal_id);
  const current = r && r.goal_version === goal.version ? r : undefined;
  const pending = Boolean(current && ['pending', 'running'].includes(current.state));

  return (
    <div className="tools">
      <h3>Progress review</h3>
      {!r ? (
        <p>Compare unfinished tasks with upcoming calendar conflicts.</p>
      ) : current?.state === 'completed' &&
        current.recommendation &&
        current.tasks &&
        current.calendar ? (
        <>
          <p>{labels[current.recommendation] || current.recommendation.replaceAll('_', ' ')}</p>
          <p>
            {current.tasks.remaining} {current.tasks.remaining === 1 ? 'task' : 'tasks'} remaining.{' '}
            {current.calendar.deadline_conflicts}{' '}
            {current.calendar.deadline_conflicts === 1 ? 'calendar conflict' : 'calendar conflicts'}{' '}
            near the deadline.
          </p>
        </>
      ) : (
        <p>
          {pending
            ? 'Review in progress. Check again in 30 seconds.'
            : 'Review ' + (current ? current.state : 'out of date') + '.'}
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
                pending && current
                  ? current
                  : await ctrl.api<Review>(
                      'reviews',
                      { goal_id: goal.goal_id },
                      true,
                      (res) => validReview(res),
                      201,
                    );
              ctrl.setReview(goal.goal_id, review);
              const result = await ctrl.api<Review>(
                'reviews/' + pathId(review.review_id) + '/advance',
                {},
                false,
                (res) => validReview(res, review.review_id),
              );
              ctrl.setReview(goal.goal_id, result);
              return 'Review ' + result.state + '.';
            })
          }
        >
          {pending ? 'Check review' : 'Run review'}
        </button>
        {current && (
          <button
            type="button"
            disabled={disabled}
            onClick={() =>
              void ctrl.action(async () => {
                const result = await ctrl.api<Review>(
                  'reviews/' + pathId(current.review_id),
                  undefined,
                  false,
                  (res) => validReview(res, current.review_id),
                );
                ctrl.setReview(goal.goal_id, result);
                return 'Review ' + result.state + '.';
              })
            }
          >
            Refresh status
          </button>
        )}
        {pending && current && (
          <button
            type="button"
            disabled={disabled}
            onClick={() =>
              void ctrl.action(async () => {
                const result = await ctrl.api<Review>(
                  'reviews/' + pathId(current.review_id) + '/cancel',
                  {},
                  false,
                  (res) => validReview(res, current.review_id),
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
