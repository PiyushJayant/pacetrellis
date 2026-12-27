import type { FormEvent } from 'react';
import { RequestError } from '../lib/errors';
import { labels } from '../lib/labels';
import { formatDate, formatTime } from '../lib/time';
import type { Booking, GoalSummary, StudyPlan } from '../lib/types';
import { sameBooking, validBooking, validStudyPlan } from '../lib/validators';
import type { ConsoleController } from '../state/useConsoleState';
import { ArrowRightIcon } from './Icons';

export function PlanPanel({ ctrl, goal }: { ctrl: ConsoleController; goal: GoalSummary }) {
  const disabled = ctrl.busy || !ctrl.trustedOrigin;
  const plan = ctrl.plans.get(goal.goal_id);

  const onSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const body = {
      goal_id: goal.goal_id,
      minutes_per_task: Number(data.get('minutes_per_task')),
      daily_limit: Number(data.get('daily_limit')),
    };
    void ctrl.action(async () => {
      ctrl.deletePlan(goal.goal_id);
      const result = await ctrl.api<StudyPlan>('learning/plan', body);
      if (!validStudyPlan(result, body, goal.version)) {
        throw new RequestError('Cannot verify the schedule. Refresh to continue.');
      }
      ctrl.setPlan(goal.goal_id, result);
      return 'Schedule preview ready.';
    });
  };

  return (
    <div className="tools">
      <h3>Study schedule</h3>
      <p>
        Check up to 30 days, stopping at the deadline. This preview leaves your calendar unchanged.
      </p>
      <form key={goal.goal_id} onSubmit={onSubmit}>
        <div className="settings">
          <label>
            Minutes per task
            <input
              type="number"
              required
              min={15}
              max={180}
              name="minutes_per_task"
              defaultValue={plan?.minutes_per_task ?? 45}
              disabled={disabled}
            />
          </label>
          <label>
            Tasks per day
            <input
              type="number"
              required
              min={1}
              max={8}
              name="daily_limit"
              defaultValue={plan?.daily_limit ?? 3}
              disabled={disabled}
            />
          </label>
        </div>
        <button type="submit" disabled={disabled}>
          Preview schedule
        </button>
      </form>
      {plan && (
        <>
          <div className="between">
            <p>
              {plan.timezone} working hours {plan.work_hours}
            </p>
            <button
              type="button"
              className="plain link-btn icon-btn"
              disabled={disabled}
              onClick={() => ctrl.openSection('settings', 'general')}
            >
              <span>Change in Settings</span>
              <ArrowRightIcon />
            </button>
          </div>
          {plan.blockers.map((issue, i) => {
            const reason =
              issue === 'insufficient_capacity'
                ? 'Not enough free time for every task in the period checked up to ' +
                  formatDate(plan.horizon_end, plan.timezone) +
                  ' (' +
                  plan.timezone +
                  ').'
                : labels[issue] || issue.replaceAll('_', ' ');
            return (
              <p key={issue + '-' + i} className="warning">
                {reason}
              </p>
            );
          })}
          {plan.unscheduled_ids.length > 0 && (
            <p>Unscheduled task IDs {plan.unscheduled_ids.join(', ')}</p>
          )}
          {plan.missing_ids.length > 0 && <p>Missing task IDs {plan.missing_ids.join(', ')}</p>}
          {!plan.slots.length && !plan.blockers.length && <p>All tasks finished.</p>}
          <ol>
            {plan.slots.map((slot) => (
              <li key={slot.task_id + '-' + slot.start}>
                <small>
                  {formatDate(slot.start, plan.timezone)} – {formatTime(slot.end, plan.timezone)} (
                  {plan.timezone})
                </small>
                <strong>{slot.title || 'Task ' + slot.task_id}</strong>
                <button
                  type="button"
                  disabled={disabled}
                  onClick={() =>
                    void ctrl.action(async () => {
                      const proposal = await ctrl.submitDecision<Booking>(
                        'bookings/study',
                        {
                          goal_id: goal.goal_id,
                          version: plan.version,
                          task_id: slot.task_id,
                          title: slot.title,
                          start: slot.start,
                          timezone: plan.timezone,
                          minutes_per_task: plan.minutes_per_task,
                          daily_limit: plan.daily_limit,
                        },
                        false,
                        (b) =>
                          validBooking(b, 'pending') &&
                          b.study?.goal_id === goal.goal_id &&
                          b.study.version === plan.version &&
                          b.study.task_id === slot.task_id &&
                          b.title === slot.title &&
                          !b.description &&
                          b.timezone === plan.timezone &&
                          b.duration_minutes === plan.minutes_per_task &&
                          Date.parse(b.start) === Date.parse(slot.start) &&
                          !/\.\d*[1-9]/.test(b.start),
                      );
                      ctrl.deletePlan(goal.goal_id);
                      await ctrl.refresh(goal.goal_id);
                      const row = document.getElementById('booking-' + proposal.booking_id);
                      if (!row || !ctrl.bookingsRef.current.some((b) => sameBooking(b, proposal))) {
                        throw new RequestError('Proposal changed. Preview the schedule again.');
                      }
                      const bookingId = proposal.booking_id;
                      ctrl.focusAfterActionRef.current = () => {
                        const target = document.getElementById('booking-' + bookingId);
                        (target?.querySelector('button') as HTMLElement | null)?.focus();
                      };
                      return 'Review the proposal in the inbox. Your calendar is unchanged.';
                    })
                  }
                >
                  Propose this slot
                </button>
              </li>
            ))}
          </ol>
        </>
      )}
    </div>
  );
}
