import { type FormEvent, useCallback, useEffect, useId, useRef, useState } from 'react';
import { flushSync } from 'react-dom';
import { RequestError } from '../lib/errors';
import { validateLocalDeadline } from '../lib/time';
import type { BatchCreationReceipt, BatchCreationResultItem, CreateBatchItem } from '../lib/types';
import { validBatchReceipt } from '../lib/workspaceValidators';
import type { ConsoleController } from '../state/useConsoleState';

type ItemKind = 'create_task' | 'create_note';

interface DraftRow {
  key: number;
  operation: ItemKind;
  title: string;
  description: string;
  priority: 'low' | 'medium' | 'high';
  dueDate: string;
  dueAt: string;
  content: string;
  tags: string;
}

function blankRow(key: number, operation: ItemKind): DraftRow {
  return {
    key,
    operation,
    title: '',
    description: '',
    priority: 'medium',
    dueDate: '',
    dueAt: '',
    content: '',
    tags: '',
  };
}

export function BatchCreateDialog({
  ctrl,
  dialogRef,
  defaultKind = 'create_note',
  heading = 'Create tasks & notes',
  onCreated,
}: {
  ctrl: ConsoleController;
  dialogRef: React.RefObject<HTMLDialogElement | null>;
  defaultKind?: ItemKind;
  heading?: string;
  onCreated?: (items: BatchCreationResultItem[]) => void;
}) {
  const dialogId = useId();
  const feedbackRef = useRef<HTMLDivElement>(null);
  const [seq, setSeq] = useState(1);
  const [rows, setRows] = useState<DraftRow[]>(() => [blankRow(1, defaultKind)]);
  const [error, setError] = useState('');
  const [receipt, setReceipt] = useState<BatchCreationReceipt | null>(null);
  const disabled = ctrl.busy || !ctrl.trustedOrigin || receipt !== null;
  const [pendingFocusKey, setPendingFocusKey] = useState<number | null>(null);

  useEffect(() => {
    setRows([blankRow(1, defaultKind)]);
    setSeq(1);
    setError('');
    setReceipt(null);
    setPendingFocusKey(null);
  }, [ctrl.resetEpoch, defaultKind]);

  useEffect(() => {
    if (pendingFocusKey === null) return;
    const input = document.getElementById(`batch-title-${dialogId}-${pendingFocusKey}`);
    if (input instanceof HTMLInputElement) input.focus();
    setPendingFocusKey(null);
  }, [dialogId, pendingFocusKey, rows.length]);

  useEffect(() => {
    if (error || receipt) feedbackRef.current?.focus();
  }, [error, receipt]);

  const resetForm = useCallback(() => {
    setSeq(1);
    setRows([blankRow(1, defaultKind)]);
    setError('');
    setReceipt(null);
    setPendingFocusKey(null);
  }, [defaultKind]);

  const updateRow = (key: number, patch: Partial<DraftRow>) => {
    setRows((prev) => prev.map((row) => (row.key === key ? { ...row, ...patch } : row)));
    setError('');
  };

  const addRow = (operation: ItemKind) => {
    if (rows.length >= 32) {
      setError('You can create at most 32 items in one batch.');
      return;
    }
    const nextKey = seq + 1;
    setSeq(nextKey);
    setRows((prev) => [...prev, blankRow(nextKey, operation)]);
    setPendingFocusKey(nextKey);
    setError('');
    setReceipt(null);
  };

  const removeRow = (key: number) => {
    setRows((prev) => (prev.length > 1 ? prev.filter((row) => row.key !== key) : prev));
    setError('');
  };

  const moveRow = (index: number, delta: -1 | 1) => {
    const target = index + delta;
    if (target < 0 || target >= rows.length) return;
    setRows((prev) => {
      const next = [...prev];
      const [item] = next.splice(index, 1);
      next.splice(target, 0, item);
      return next;
    });
  };

  const buildPayload = (): CreateBatchItem[] | null => {
    const items: CreateBatchItem[] = [];
    for (let i = 0; i < rows.length; i += 1) {
      const row = rows[i];
      const label = `Item ${i + 1}`;
      const title = row.title.trim();
      if (!title || title.length > 256 || title.includes('\0')) {
        setError(`${label}: enter a title between 1 and 256 characters.`);
        return null;
      }
      if (row.operation === 'create_task') {
        if (row.description.length > 4096 || row.description.includes('\0')) {
          setError(`${label}: description must be at most 4,096 characters.`);
          return null;
        }
        const dueDate = row.dueDate.trim();
        if (dueDate && !/^\d{4}-\d{2}-\d{2}$/.test(dueDate)) {
          setError(`${label}: due date must use YYYY-MM-DD.`);
          return null;
        }
        let dueAt = '';
        if (row.dueAt.trim()) {
          const checked = validateLocalDeadline(row.dueAt.trim());
          if (!checked.ok) {
            setError(
              checked.reason === 'missing'
                ? `${label}: chosen due time does not exist in your browser time zone.`
                : `${label}: chosen due time occurs twice in your browser time zone.`,
            );
            return null;
          }
          dueAt = checked.iso;
          if (dueDate && row.dueAt.trim().slice(0, 10) !== dueDate) {
            setError(`${label}: due date does not match the selected due time date.`);
            return null;
          }
        }
        items.push({
          operation: 'create_task',
          args: {
            title,
            description: row.description,
            priority: row.priority,
            // The server derives the date of a timed task in the workspace time zone.
            due_date: dueAt ? '' : dueDate,
            due_at: dueAt,
          },
        });
      } else {
        if (!row.content.trim() || row.content.length > 65536 || row.content.includes('\0')) {
          setError(`${label}: note content must be 1 to 65,536 characters.`);
          return null;
        }
        if (row.tags.length > 1024 || row.tags.includes('\0')) {
          setError(`${label}: tags must be at most 1,024 characters.`);
          return null;
        }
        items.push({
          operation: 'create_note',
          args: {
            title,
            content: row.content,
            tags: row.tags,
          },
        });
      }
    }
    return items;
  };

  const onSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (disabled || ctrl.busyRef.current) return;
    setError('');
    const items = buildPayload();
    if (!items) return;
    const ops = items.map((item) => item.operation);
    void ctrl.action(async () => {
      let result: BatchCreationReceipt;
      try {
        result = await ctrl.api<BatchCreationReceipt>(
          'creations',
          { items },
          true,
          (res) => validBatchReceipt(res, ops),
          200,
        );
      } catch (err) {
        if (!(err instanceof RequestError)) throw err;
        setError(err.message);
        return;
      }
      flushSync(() => setReceipt(result));
      onCreated?.(result.items);
      return result.replayed
        ? 'Replayed previous batch creation receipt.'
        : `Created ${result.items.length} item${result.items.length === 1 ? '' : 's'}.`;
    });
  };

  return (
    <dialog
      ref={dialogRef}
      className="batch-dialog"
      onClose={resetForm}
      aria-labelledby={`batch-create-heading-${dialogId}`}
      onCancel={(event) => {
        if (ctrl.busyRef.current) event.preventDefault();
      }}
    >
      <form onSubmit={onSubmit}>
        <div className="dialog-body">
          <div className="between">
            <h2 id={`batch-create-heading-${dialogId}`}>{heading}</h2>
            <small>{rows.length} of 32 items</small>
          </div>
          <p>
            Submit tasks and notes together as one atomic batch. Retries keep the same operation key.
          </p>
          <div className="panel-stack">
            {rows.map((row, index) => (
              <fieldset key={row.key} className="batch-row">
                <legend>
                  Item {index + 1} · {row.operation === 'create_task' ? 'Task' : 'Note'}
                </legend>
                <div className="between">
                  <select
                    aria-label={`Item ${index + 1} type`}
                    value={row.operation}
                    disabled={disabled}
                    onChange={(event) =>
                      updateRow(row.key, { operation: event.currentTarget.value as ItemKind })
                    }
                  >
                    <option value="create_task">Task</option>
                    <option value="create_note">Note</option>
                  </select>
                  <div className="row">
                    <button
                      type="button"
                      className="plain"
                      disabled={disabled || index === 0}
                      onClick={() => moveRow(index, -1)}
                    >
                      Up
                    </button>
                    <button
                      type="button"
                      className="plain"
                      disabled={disabled || index === rows.length - 1}
                      onClick={() => moveRow(index, 1)}
                    >
                      Down
                    </button>
                    <button
                      type="button"
                      className="plain danger"
                      disabled={disabled || rows.length === 1}
                      onClick={() => removeRow(row.key)}
                    >
                      Remove
                    </button>
                  </div>
                </div>
                <label htmlFor={`batch-title-${dialogId}-${row.key}`}>Title</label>
                <input
                  id={`batch-title-${dialogId}-${row.key}`}
                  maxLength={256}
                  required
                  value={row.title}
                  disabled={disabled}
                  onChange={(event) => updateRow(row.key, { title: event.currentTarget.value })}
                />
                {row.operation === 'create_task' ? (
                  <>
                    <label htmlFor={`batch-desc-${dialogId}-${row.key}`}>Description (optional)</label>
                    <textarea
                      id={`batch-desc-${dialogId}-${row.key}`}
                      rows={2}
                      maxLength={4096}
                      value={row.description}
                      disabled={disabled}
                      onChange={(event) =>
                        updateRow(row.key, { description: event.currentTarget.value })
                      }
                    />
                    <div className="settings">
                      <div>
                        <label htmlFor={`batch-prio-${dialogId}-${row.key}`}>Priority</label>
                        <select
                          id={`batch-prio-${dialogId}-${row.key}`}
                          value={row.priority}
                          disabled={disabled}
                          onChange={(event) =>
                            updateRow(row.key, {
                              priority: event.currentTarget.value as DraftRow['priority'],
                            })
                          }
                        >
                          <option value="low">low</option>
                          <option value="medium">medium</option>
                          <option value="high">high</option>
                        </select>
                      </div>
                      <div>
                        <label htmlFor={`batch-date-${dialogId}-${row.key}`}>Due date (optional)</label>
                        <input
                          id={`batch-date-${dialogId}-${row.key}`}
                          type="date"
                          value={row.dueDate}
                          disabled={disabled}
                          onChange={(event) =>
                            updateRow(row.key, { dueDate: event.currentTarget.value })
                          }
                        />
                      </div>
                    </div>
                    <label htmlFor={`batch-dueat-${dialogId}-${row.key}`}>
                      Due date &amp; time (optional, {ctrl.deadlineZone || 'local zone'})
                    </label>
                    <input
                      id={`batch-dueat-${dialogId}-${row.key}`}
                      type="datetime-local"
                      value={row.dueAt}
                      disabled={disabled}
                      onChange={(event) =>
                        updateRow(row.key, { dueAt: event.currentTarget.value })
                      }
                    />
                  </>
                ) : (
                  <>
                    <label htmlFor={`batch-content-${dialogId}-${row.key}`}>Content</label>
                    <textarea
                      id={`batch-content-${dialogId}-${row.key}`}
                      rows={3}
                      maxLength={65536}
                      required
                      value={row.content}
                      disabled={disabled}
                      onChange={(event) =>
                        updateRow(row.key, { content: event.currentTarget.value })
                      }
                    />
                    <label htmlFor={`batch-tags-${dialogId}-${row.key}`}>Tags (comma-separated, optional)</label>
                    <input
                      id={`batch-tags-${dialogId}-${row.key}`}
                      maxLength={1024}
                      placeholder="systems,notes"
                      value={row.tags}
                      disabled={disabled}
                      onChange={(event) => updateRow(row.key, { tags: event.currentTarget.value })}
                    />
                  </>
                )}
              </fieldset>
            ))}
          </div>
          {error && (
            <div ref={feedbackRef} tabIndex={-1} className="warning" role="alert">
              {error}
            </div>
          )}
          {receipt && (
            <div ref={feedbackRef} tabIndex={-1} className="subcard" role="status">
              <strong>
                {receipt.replayed ? 'Replayed previous receipt.' : 'Batch created.'}
              </strong>
              <ul className="data-list" aria-label="Created items">
                {receipt.items.map((item) => (
                  <li key={`${item.operation}:${item.id}`} className="data-item">
                    {item.operation === 'create_task' ? 'Task' : 'Note'} #{item.id}
                  </li>
                ))}
              </ul>
            </div>
          )}
        </div>
        <div className="between dialog-footer batch-footer">
          <div className="row">
            <button
              type="button"
              disabled={disabled || rows.length >= 32}
              onClick={() => addRow('create_task')}
            >
              Add task
            </button>
            <button
              type="button"
              disabled={disabled || rows.length >= 32}
              onClick={() => addRow('create_note')}
            >
              Add note
            </button>
          </div>
          <div className="row">
            <button
              type="button"
              disabled={ctrl.busy}
              onClick={() => dialogRef.current?.close()}
            >
              Close
            </button>
            <button type="submit" className="primary" disabled={disabled}>
              Create batch
            </button>
          </div>
        </div>
      </form>
    </dialog>
  );
}
