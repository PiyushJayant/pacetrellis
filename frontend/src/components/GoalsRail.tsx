import type { GoalSummary } from '../lib/types';
import type { ConsoleController } from '../state/useConsoleState';

export function GoalsRail({
  ctrl,
  filtered,
  focus,
}: {
  ctrl: ConsoleController;
  filtered: GoalSummary[];
  focus: GoalSummary | undefined;
}) {
  const disabled = ctrl.busy || !ctrl.trustedOrigin;

  return (
    <div className="rail">
      <label htmlFor="filter">Show goals</label>
      <small id="filter-help">Filters up to 100 goals, with active deadlines first.</small>
      <select
        ref={ctrl.refs.filterSelectRef}
        id="filter"
        aria-describedby="filter-help"
        defaultValue="all"
        disabled={disabled}
        onChange={(event) => ctrl.applyFilter(event.currentTarget.value)}
      >
        <option value="all">All statuses</option>
        <option value="active">Active</option>
        <option value="paused">Paused</option>
        <option value="completed">Completed</option>
        <option value="cancelled">Cancelled</option>
        <option value="failed">Failed</option>
      </select>
      <nav id="goals" aria-label="Select goal">
        {filtered.map((goal) => (
          <button
            key={goal.goal_id}
            type="button"
            disabled={disabled}
            aria-current={goal === focus ? 'true' : undefined}
            onClick={() => {
              if (ctrl.busyRef.current) return;
              ctrl.setSelectedSync(goal.goal_id);
              ctrl.refs.detailRef.current?.focus();
            }}
          >
            {goal.outcome}
            <small>
              {goal.done_count} of {goal.total} done, {goal.state}
            </small>
          </button>
        ))}
      </nav>
    </div>
  );
}
