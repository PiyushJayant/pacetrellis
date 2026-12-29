import { useState } from 'react';
import { formatFailureReason } from '../lib/labels';
import type {
  GoalSummary,
  SkillName,
  SkillTemplate,
  SkillsResponse,
  WorkflowRun,
  WorkflowStep,
} from '../lib/types';
import { pathId } from '../lib/validators';
import {
  validSkillTemplate,
  validWorkflowDraft,
  validWorkflowRun,
} from '../lib/workspaceValidators';
import type { ConsoleController } from '../state/useConsoleState';

const TEMPLATE_LABELS: Record<SkillName, string> = {
  'learning-sequence/v1': 'Sequential order',
  'parallel-review/v1': 'Pairwise review',
};

function runStateClass(state: WorkflowRun['state']): string {
  if (state === 'failed') return 'state badge-danger';
  if (state === 'paused') return 'state badge-warn';
  if (state === 'cancelled') return 'state badge-muted';
  return 'state';
}

function stepStateClass(state: WorkflowStep['state']): string {
  if (state === 'failed') return 'badge badge-danger';
  if (state === 'waiting') return 'badge badge-warn';
  if (state === 'completed' || state === 'running') return 'badge';
  return 'badge badge-muted';
}

export function WorkflowPanel({ ctrl, goal }: { ctrl: ConsoleController; goal: GoalSummary }) {
  const disabled = ctrl.busy || !ctrl.trustedOrigin;
  const [templates, setTemplates] = useState<SkillTemplate[] | null>(null);
  const [depsMap, setDepsMap] = useState<Record<number, number[]>>({});
  const [maxParallel, setMaxParallel] = useState(2);
  const [maxAttempts, setMaxAttempts] = useState(3);
  const [dagError, setDagError] = useState('');
  const run = goal.run_id ? ctrl.workflowRuns.get(goal.run_id) : undefined;
  const loadedTasks = ctrl.goalTasks.get(goal.goal_id);
  const validTasks = loadedTasks?.filter((task) => task.status !== 'missing') ?? [];

  if (goal.run_id) {
    const runId = goal.run_id;
    return (
      <div className="tools">
        <h3>Workflow run</h3>
        {!run ? (
          <p>Inspect step progress, attempts, or retry a failed workflow run.</p>
        ) : (
          <div className="panel-stack">
            <div className="between">
              <span className={runStateClass(run.state)}>{run.state}</span>
              <small>
                Revision {run.version}
                {run.batches_used !== undefined ? ` · ${run.batches_used} batches` : ''}
                {run.retries !== undefined ? ` · ${run.retries} retries` : ''}
              </small>
            </div>
            {run.failure_reason && (
              <p className="warning">Failure: {formatFailureReason(run.failure_reason)}</p>
            )}
            <ul className="data-list" aria-label="Workflow steps">
              {run.steps.map((step) => (
                <li key={step.task_id} className="data-item">
                  <div className="between">
                    <strong>
                      {step.title ? (
                        <>
                          <bdi>{step.title}</bdi> · Task #{step.task_id}
                        </>
                      ) : (
                        `Task #${step.task_id}`
                      )}
                    </strong>
                    <span className={stepStateClass(step.state)}>{step.state ?? 'pending'}</span>
                  </div>
                  <small>
                    {step.depends_on.length
                      ? `Depends on: ${step.depends_on.map((id) => `#${id}`).join(', ')}`
                      : 'No dependencies'}
                    {step.attempts !== undefined ? ` · Attempts: ${step.attempts}` : ''}
                  </small>
                </li>
              ))}
            </ul>
          </div>
        )}
        <div className="row">
          <button
            type="button"
            disabled={disabled}
            onClick={() =>
              void ctrl.action(async () => {
                const loaded = await ctrl.api<WorkflowRun>(
                  'workflows/' + pathId(runId),
                  undefined,
                  false,
                  (res) =>
                    validWorkflowRun(res) &&
                    res.run_id === runId &&
                    res.goal_id === goal.goal_id,
                );
                ctrl.setWorkflowRun(loaded);
                return `Workflow ${loaded.state}.`;
              })
            }
          >
            {run ? 'Refresh workflow' : 'Load workflow status'}
          </button>
          {run && run.state === 'failed' && (
            <button
              type="button"
              className="primary"
              disabled={disabled || (run.retries ?? 0) >= 2 || goal.checks_left === 0}
              title={
                (run.retries ?? 0) >= 2
                  ? 'Maximum retry count reached.'
                  : goal.checks_left === 0
                    ? 'No checks left in this goal.'
                    : undefined
              }
              onClick={() =>
                ctrl.confirmChange(
                  'Retry workflow?',
                  `Retry failed workflow run (revision ${run.version}) for "${goal.outcome}".`,
                  'Retry workflow',
                  async () => {
                    const updated = await ctrl.api<WorkflowRun>(
                      'workflows/' + pathId(run.run_id) + '/retry',
                      { version: run.version },
                      true,
                      (res) =>
                        validWorkflowRun(res) &&
                        res.run_id === run.run_id &&
                        res.goal_id === goal.goal_id &&
                        res.state === 'active' &&
                        res.version === run.version + 1,
                    );
                    ctrl.refs.decisionDialogRef.current?.close();
                    await ctrl.refresh(goal.goal_id);
                    ctrl.setWorkflowRun(updated);
                    return 'Workflow retry requested.';
                  },
                )
              }
            >
              Retry workflow
            </button>
          )}
        </div>
      </div>
    );
  }

  const toggleDependency = (taskId: number, parentId: number, checked: boolean) => {
    setDagError('');
    setDepsMap((prev) => {
      const current = prev[taskId] ?? [];
      const next = checked
        ? Array.from(new Set([...current, parentId]))
        : current.filter((id) => id !== parentId);
      return { ...prev, [taskId]: next };
    });
  };

  const launchCustomWorkflow = () => {
    setDagError('');
    const steps = validTasks.map((task) => ({
      task_id: task.task_id,
      depends_on: (depsMap[task.task_id] ?? []).filter((id) =>
        validTasks.some((candidate) => candidate.task_id === id && id !== task.task_id),
      ),
    }));
    const error = validWorkflowDraft(steps);
    if (error) {
      setDagError(error);
      return;
    }
    if (
      !Number.isInteger(maxParallel) ||
      maxParallel < 1 ||
      maxParallel > 4 ||
      !Number.isInteger(maxAttempts) ||
      maxAttempts < 1 ||
      maxAttempts > 5
    ) {
      setDagError('Parallel limit must be 1–4 and max attempts must be 1–5.');
      return;
    }
    ctrl.confirmChange(
      'Start custom workflow?',
      `Start a ${steps.length}-step workflow for "${goal.outcome}" (up to ${maxParallel} parallel, ${maxAttempts} attempts per step).`,
      'Start workflow',
      async () => {
        const started = await ctrl.api<WorkflowRun>(
          'workflows',
          {
            goal_id: goal.goal_id,
            steps,
            max_parallel: maxParallel,
            max_attempts: maxAttempts,
          },
          true,
          (res) => validWorkflowRun(res) && res.goal_id === goal.goal_id,
          201,
        );
        ctrl.refs.decisionDialogRef.current?.close();
        await ctrl.refresh(goal.goal_id);
        ctrl.setWorkflowRun(started);
        return 'Custom workflow started.';
      },
    );
  };

  return (
    <div className="tools">
      <h3>Workflow templates</h3>
      {!templates ? (
        <p>Start a reusable execution template for this goal&apos;s tasks.</p>
      ) : !templates.length ? (
        <p>No workflow templates are available right now.</p>
      ) : (
        <ul className="data-list" aria-label="Workflow templates">
          {templates.map((tpl) => {
            const label = TEMPLATE_LABELS[tpl.skill];
            return (
              <li key={tpl.skill} className="data-item">
                <div className="between">
                  <strong>{label}</strong>
                  <button
                    type="button"
                    disabled={disabled}
                    onClick={() =>
                      ctrl.confirmChange(
                        `Launch ${label}?`,
                        `${tpl.description} Goal: ${goal.outcome}`,
                        'Launch template',
                        async () => {
                          const launched = await ctrl.api<WorkflowRun>(
                            'skills/launch',
                            { skill: tpl.skill, goal_id: goal.goal_id },
                            true,
                            (res) =>
                              validWorkflowRun(res) &&
                              res.goal_id === goal.goal_id &&
                              res.skill === tpl.skill,
                            201,
                          );
                          ctrl.setWorkflowRun(launched);
                          ctrl.refs.decisionDialogRef.current?.close();
                          await ctrl.refresh(goal.goal_id);
                          return `Launched ${label}.`;
                        },
                      )
                    }
                  >
                    Launch
                  </button>
                </div>
                <small>{tpl.description}</small>
              </li>
            );
          })}
        </ul>
      )}
      <div className="row">
        <button
          type="button"
          disabled={disabled}
          onClick={() =>
            void ctrl.action(async () => {
              const catalog = await ctrl.api<SkillsResponse>(
                'skills',
                undefined,
                false,
                (res) =>
                  Boolean(res) &&
                  typeof res === 'object' &&
                  Array.isArray((res as SkillsResponse).templates) &&
                  (res as SkillsResponse).templates.every(validSkillTemplate),
              );
              setTemplates(catalog.templates);
              return catalog.templates.length
                ? `Loaded ${catalog.templates.length} template${catalog.templates.length === 1 ? '' : 's'}.`
                : 'No templates available.';
            })
          }
        >
          {templates ? 'Refresh templates' : 'Browse templates'}
        </button>
      </div>
      <details className="disclosure">
        <summary>Custom workflow graph</summary>
        {!loadedTasks ? (
          <p>Click Load tasks above first to configure task dependencies.</p>
        ) : !validTasks.length ? (
          <p>No active tasks are available to wire into a workflow.</p>
        ) : (
          <div className="panel-stack">
            <div className="settings">
              <div>
                <label htmlFor={`wf-parallel-${goal.goal_id}`}>Max parallel (1–4)</label>
                <input
                  id={`wf-parallel-${goal.goal_id}`}
                  type="number"
                  min={1}
                  max={4}
                  value={maxParallel}
                  disabled={disabled}
                  onChange={(event) => setMaxParallel(Number(event.currentTarget.value))}
                />
              </div>
              <div>
                <label htmlFor={`wf-attempts-${goal.goal_id}`}>Max attempts (1–5)</label>
                <input
                  id={`wf-attempts-${goal.goal_id}`}
                  type="number"
                  min={1}
                  max={5}
                  value={maxAttempts}
                  disabled={disabled}
                  onChange={(event) => setMaxAttempts(Number(event.currentTarget.value))}
                />
              </div>
            </div>
            <ul className="data-list" aria-label="Custom workflow steps">
              {validTasks.map((task) => {
                const selectedDeps = depsMap[task.task_id] ?? [];
                const others = validTasks.filter((other) => other.task_id !== task.task_id);
                return (
                  <li key={task.task_id} className="data-item">
                    <strong>
                      {task.title ? (
                        <>
                          <bdi>{task.title}</bdi> · Task #{task.task_id}
                        </>
                      ) : (
                        `Task #${task.task_id}`
                      )}
                    </strong>
                    {others.length > 0 && (
                      <div className="dag-deps" role="group" aria-label={`Dependencies for task ${task.task_id}`}>
                        <small>Depends on:</small>
                        {others.map((other) => (
                          <label key={other.task_id} className="check-row">
                            <input
                              type="checkbox"
                              checked={selectedDeps.includes(other.task_id)}
                              disabled={disabled}
                              onChange={(event) =>
                                toggleDependency(
                                  task.task_id,
                                  other.task_id,
                                  event.currentTarget.checked,
                                )
                              }
                            />
                            <span>Task #{other.task_id}</span>
                          </label>
                        ))}
                      </div>
                    )}
                  </li>
                );
              })}
            </ul>
            {dagError && (
              <p className="warning" role="alert">
                {dagError}
              </p>
            )}
            <div className="row">
              <button
                type="button"
                className="primary"
                disabled={disabled}
                onClick={launchCustomWorkflow}
              >
                Start custom workflow
              </button>
            </div>
          </div>
        )}
      </details>
    </div>
  );
}

