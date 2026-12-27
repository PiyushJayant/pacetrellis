import { useState } from 'react';
import type {
  GoalSummary,
  SkillName,
  SkillTemplate,
  SkillsResponse,
  WorkflowRun,
  WorkflowStep,
} from '../lib/types';
import { pathId } from '../lib/validators';
import { validSkillTemplate, validWorkflowRun } from '../lib/workspaceValidators';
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
  const run = goal.run_id ? ctrl.workflowRuns.get(goal.run_id) : undefined;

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
              <p className="warning">
                Failure:{' '}
                {run.failure_reason === 'budget_exhausted'
                  ? 'check budget exhausted'
                  : run.failure_reason === 'worker_timeout'
                    ? 'worker timed out'
                    : run.failure_reason.replaceAll('_', ' ')}
              </p>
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
    </div>
  );
}
