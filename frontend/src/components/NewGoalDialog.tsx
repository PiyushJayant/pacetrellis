import { type FormEvent, useCallback, useRef, useState } from 'react';
import { flushSync } from 'react-dom';
import { validateLocalDeadline } from '../lib/time';
import type { BatchCreationResultItem, GoalReceipt, TaskPage } from '../lib/types';
import { createdGoal, parseSelectedTaskIds, pathId } from '../lib/validators';
import type { ConsoleController } from '../state/useConsoleState';
import { BatchCreateDialog } from './BatchCreateDialog';

export function NewGoalDialog({ ctrl }: { ctrl: ConsoleController }) {
  const disabled = ctrl.busy || !ctrl.trustedOrigin;
  const batchDialogRef = useRef<HTMLDialogElement>(null);
  const [selectedIds, setSelectedIds] = useState<number[] | null>([]);
  const [countText, setCountText] = useState('0 of 32 selected');

  const syncPicker = useCallback(() => {
    const raw = ctrl.refs.idsRef.current?.value ?? '';
    const ids = parseSelectedTaskIds(raw);
    flushSync(() => {
      setSelectedIds(ids);
      setCountText(ids ? ids.length + ' of 32 selected' : 'Check the task IDs');
    });
  }, [ctrl.refs.idsRef]);

  const handleClose = useCallback(() => {
    ctrl.resetPicker();
    syncPicker();
  }, [ctrl, syncPicker]);

  const chooseTask = (checked: boolean, id: number) => {
    const ids = parseSelectedTaskIds(ctrl.refs.idsRef.current?.value ?? '');
    if (!ids || (checked && ids.length >= 32)) {
      syncPicker();
      ctrl.notice(
        ids
          ? 'Remove a task before selecting another.'
          : 'Check the IDs for duplicates or missing numbers before selecting more tasks.',
        true,
      );
      return;
    }
    if (ctrl.refs.idsRef.current) {
      ctrl.refs.idsRef.current.value = (
        checked ? [...ids, id] : ids.filter((i) => i !== id)
      ).join(', ');
    }
    syncPicker();
    ctrl.notice('');
  };

  const appendCreatedTasks = (items: BatchCreationResultItem[]) => {
    const createdTaskIds = items
      .filter((item) => item.operation === 'create_task')
      .map((item) => item.id);
    if (!createdTaskIds.length || !ctrl.refs.idsRef.current) return;
    const current = parseSelectedTaskIds(ctrl.refs.idsRef.current.value) ?? [];
    const merged = Array.from(new Set([...current, ...createdTaskIds])).slice(0, 32);
    ctrl.refs.idsRef.current.value = merged.join(', ');
    syncPicker();
  };

  const browseTasks = async (beforeId?: number | null) => {
    if (ctrl.busyRef.current) return;
    let loaded = false;
    await ctrl.action(async () => {
      const path = 'console/tasks' + (beforeId ? '?before_id=' + pathId(beforeId) : '');
      const page = await ctrl.api<TaskPage>(path, undefined, false, (res) => {
        if (!res || typeof res !== 'object') return false;
        const p = res as Partial<TaskPage>;
        return (
          Array.isArray(p.tasks) &&
          p.tasks.length <= 20 &&
          p.tasks.every(
            (t) =>
              t &&
              typeof t === 'object' &&
              Number.isSafeInteger(t.task_id) &&
              t.task_id > 0 &&
              typeof t.title === 'string' &&
              ['pending', 'in_progress', 'done'].includes(t.status),
          ) &&
          (p.next_before_id === null ||
            (Number.isSafeInteger(p.next_before_id) && (p.next_before_id as number) > 0))
        );
      });
      ctrl.setPicker({
        open: true,
        beforeId: beforeId ?? null,
        nextBeforeId: page.next_before_id,
        tasks: page.tasks,
      });
      if (ctrl.refs.taskListRef.current) ctrl.refs.taskListRef.current.scrollTop = 0;
      syncPicker();
      loaded = true;
    });
    if (loaded && ctrl.refs.createDialogRef.current?.open) {
      const target =
        (ctrl.refs.taskListRef.current?.querySelector('input') as HTMLElement | null) ||
        ctrl.refs.idsRef.current;
      target?.focus();
    }
  };

  const onSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = event.currentTarget;
    const outcomeEl = form.elements.namedItem('outcome') as HTMLTextAreaElement;
    const deadlineEl = form.elements.namedItem('deadline') as HTMLInputElement;
    const checksEl = form.elements.namedItem('checks') as HTMLInputElement;
    const sourceEl = form.elements.namedItem('source_request') as HTMLTextAreaElement | null;
    const intervalEl = form.elements.namedItem('check_interval_seconds') as HTMLInputElement | null;
    const outcome = outcomeEl.value.trim();
    const rawSource = sourceEl?.value.trim() ?? '';
    const sourceRequest = rawSource || outcome;
    const checkIntervalSeconds = intervalEl?.value ? Number(intervalEl.value) : 3600;
    const taskIds = parseSelectedTaskIds(ctrl.refs.idsRef.current?.value ?? '');
    if (!outcome || !taskIds?.length) {
      ctrl.notice('Enter a goal and up to 32 distinct, positive task IDs.', true);
      (outcome ? ctrl.refs.idsRef.current : outcomeEl)?.focus();
      return;
    }
    if (sourceRequest.length > 1000 || sourceRequest.includes('\0')) {
      ctrl.notice('Source request must be between 1 and 1,000 characters.', true);
      sourceEl?.focus();
      return;
    }
    if (
      !Number.isInteger(checkIntervalSeconds) ||
      checkIntervalSeconds < 60 ||
      checkIntervalSeconds > 86400
    ) {
      ctrl.notice('Check interval must be between 60 and 86,400 seconds.', true);
      intervalEl?.focus();
      return;
    }
    const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
    if (zone !== ctrl.deadlineZone) {
      ctrl.setDeadlineZone(zone);
      ctrl.notice('The browser time zone changed. Review the deadline before creating your goal.', true);
      deadlineEl.focus();
      return;
    }
    const check = validateLocalDeadline(deadlineEl.value);
    if (!check.ok) {
      ctrl.notice(
        check.reason === 'missing'
          ? 'Choose a deadline that exists in your local time zone.'
          : 'That time occurs twice in your local time zone. Choose a different deadline.',
        true,
      );
      deadlineEl.focus();
      return;
    }
    const body = {
      outcome,
      source_request: sourceRequest,
      task_ids: taskIds,
      max_checks: Number(checksEl.value),
      check_interval_seconds: checkIntervalSeconds,
      deadline: check.iso,
    };
    void ctrl.action(async () => {
      const goal = await ctrl.api<GoalReceipt>(
        'task-goals',
        body,
        true,
        (result) => createdGoal(result, body),
        201,
      );
      ctrl.refs.createDialogRef.current?.close();
      form.reset();
      if (ctrl.refs.filterSelectRef.current) ctrl.refs.filterSelectRef.current.value = 'all';
      ctrl.applyFilter('all');
      await ctrl.refresh(goal.goal_id);
      return 'Goal created.';
    });
  };

  return (
    <>
      <dialog
        ref={ctrl.refs.createDialogRef}
        id="create"
        aria-labelledby="new-heading"
        onClose={handleClose}
        onCancel={(event) => {
          if (ctrl.busyRef.current) event.preventDefault();
        }}
      >
        <form id="new-goal" onSubmit={onSubmit}>
          <div className="dialog-body">
            <h2 id="new-heading">New goal</h2>
            <label htmlFor="outcome">What do you want to finish?</label>
            <textarea
              id="outcome"
              name="outcome"
              rows={2}
              maxLength={500}
              required
              autoFocus
              disabled={disabled}
            />
            <fieldset id="picker">
              <legend>Tasks in plan order</legend>
              <div className="between">
                <button
                  type="button"
                  id="browse-tasks"
                  aria-controls="task-list"
                  disabled={disabled}
                  onClick={() => void browseTasks()}
                >
                  {ctrl.picker.open
                    ? ctrl.picker.beforeId !== null
                      ? 'Newest tasks'
                      : 'Refresh tasks'
                    : 'Browse open tasks'}
                </button>
                <button
                  type="button"
                  className="plain"
                  disabled={disabled}
                  onClick={() => batchDialogRef.current?.showModal()}
                >
                  Create tasks first
                </button>
                <button
                  type="button"
                  id="older-tasks"
                  aria-controls="task-list"
                  hidden={!ctrl.picker.open || ctrl.picker.nextBeforeId === null}
                  disabled={disabled}
                  onClick={() => void browseTasks(ctrl.picker.nextBeforeId)}
                >
                  Older tasks
                </button>
              </div>
              <div
                ref={ctrl.refs.taskListRef}
                id="task-list"
                role="group"
                aria-label="Your open tasks"
                hidden={!ctrl.picker.open}
              >
                {ctrl.picker.open &&
                  (ctrl.picker.tasks.length ? (
                    ctrl.picker.tasks.map((task) => (
                      <label key={task.task_id}>
                        <input
                          type="checkbox"
                          value={task.task_id}
                          checked={selectedIds?.includes(task.task_id) ?? false}
                          disabled={disabled}
                          onChange={(event) => chooseTask(event.currentTarget.checked, task.task_id)}
                        />
                        <span>
                          <bdi>{task.title}</bdi>
                          <small>
                            #{task.task_id} · {task.status.replaceAll('_', ' ')}
                          </small>
                        </span>
                      </label>
                    ))
                  ) : (
                    <p>
                      {ctrl.picker.beforeId !== null
                        ? 'No more open tasks.'
                        : 'No open tasks. You can enter existing task IDs below.'}
                    </p>
                  ))}
              </div>
              <div className="between">
                <label htmlFor="ids">Task IDs</label>
                <small id="task-count" role="status">
                  {countText}
                </small>
              </div>
              <input
                ref={ctrl.refs.idsRef}
                id="ids"
                name="ids"
                required
                maxLength={640}
                aria-describedby="id-help"
                autoComplete="off"
                defaultValue=""
                disabled={disabled}
                onInput={syncPicker}
              />
              <small id="id-help">
                Select up to 32 tasks in order, or type their IDs separated by commas. Edit the IDs
                to reorder them.
              </small>
            </fieldset>
            <label htmlFor="deadline">
              Deadline in your browser time zone (<span id="deadline-zone">{ctrl.deadlineZone}</span>)
            </label>
            {ctrl.preferredTimeZone &&
              ctrl.deadlineZone &&
              ctrl.preferredTimeZone !== ctrl.deadlineZone && (
                <small className="warning">
                  Your saved preference is {ctrl.preferredTimeZone}. Deadlines entered here use{' '}
                  {ctrl.deadlineZone}.
                </small>
              )}
            <input
              id="deadline"
              name="deadline"
              type="datetime-local"
              required
              disabled={disabled}
            />
            <label htmlFor="checks">Maximum checks</label>
            <input
              id="checks"
              name="checks"
              type="number"
              min={1}
              max={1000}
              defaultValue={100}
              required
              disabled={disabled}
            />
            <details className="disclosure">
              <summary>Advanced options</summary>
              <label htmlFor="source-request">Source request (optional)</label>
              <textarea
                id="source-request"
                name="source_request"
                rows={2}
                maxLength={1000}
                placeholder="Defaults to your goal outcome."
                disabled={disabled}
              />
              <label htmlFor="check-interval">Check interval (seconds, 60–86400)</label>
              <input
                id="check-interval"
                name="check_interval_seconds"
                type="number"
                min={60}
                max={86400}
                defaultValue={3600}
                disabled={disabled}
              />
            </details>
            <small>When scheduling is enabled, the default check interval is one hour.</small>
            <p role="alert">{ctrl.createAlert}</p>
          </div>
          <div className="row dialog-footer">
            <button
              type="button"
              data-dismiss=""
              disabled={disabled}
              onClick={() => ctrl.refs.createDialogRef.current?.close()}
            >
              Cancel
            </button>
            <button type="submit" className="primary" disabled={disabled}>
              Create goal
            </button>
          </div>
        </form>
      </dialog>
      <BatchCreateDialog
        ctrl={ctrl}
        dialogRef={batchDialogRef}
        defaultKind="create_task"
        heading="Create tasks for this goal"
        onCreated={appendCreatedTasks}
      />
    </>
  );
}
