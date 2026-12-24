-- Read-only aggregate snapshot for an authorized operator on an isolated database.
-- Current inventory plus the last 24 hours of retained jobs and approval receipts.
-- No row identifiers, free text, preference values, or metric labels per user.
WITH approval_delays AS (
  SELECT extract(epoch FROM accepted.created_at - proposed.created_at) AS seconds
  FROM task_goal_receipts accepted JOIN task_goal_receipts proposed
    ON proposed.goal_id=accepted.goal_id AND proposed.operation='propose'
    AND proposed.result->>'approval_id'=accepted.payload->>'approval_id'
  WHERE accepted.operation='approve' AND accepted.created_at>=now()-interval '1 day'
), queued AS (
  SELECT workflow_id AS workflow_run_id, created_at FROM dispatch_jobs WHERE state='queued'
), pending AS (
  SELECT count(*) AS queued_jobs, count(workflow_run_id) AS queued_workflow_jobs,
    greatest(0, floor(extract(epoch FROM now()-min(created_at))))::bigint AS oldest_pending_seconds
  FROM queued
), recent AS (
  SELECT attempts, state, extract(epoch FROM finished_at-created_at)*1000 AS elapsed_ms
  FROM dispatch_jobs WHERE created_at>=now()-interval '1 day'
)
SELECT
  (SELECT count(*) FROM task_goals WHERE state='completed') AS completed_goals,
  (SELECT count(*) FROM task_goals WHERE state='failed') AS failed_goals,
  (SELECT count(*) FROM task_goals WHERE state='active' AND blocker IS NOT NULL) AS blocked_goals,
  (SELECT count(*) FROM workflow_runs WHERE state='completed') AS completed_workflows,
  (SELECT count(*) FROM workflow_runs WHERE state='failed') AS failed_workflows,
  pending.queued_jobs,
  pending.queued_workflow_jobs,
  pending.oldest_pending_seconds,
  -- Only this numeric aggregate is eligible for the separately approved log collector.
  jsonb_build_object(
    'oldest_pending_seconds', pending.oldest_pending_seconds,
    'expired_goal_leases', (SELECT count(*) FROM task_goals
                            WHERE state='active' AND lease_until<=now()),
    'expired_workflow_leases', (SELECT count(*) FROM workflow_steps s JOIN workflow_runs r USING(run_id)
                               WHERE r.state='active' AND s.state='running' AND s.lease_until<=now())
  ) AS dispatch_backlog,
  (SELECT count(*) FROM recent) AS jobs_24h,
  (SELECT count(*) FROM recent WHERE state='failed') AS failed_jobs_24h,
  (SELECT avg((attempts>1)::int) FROM recent) AS reissued_fraction_24h,
  (SELECT percentile_cont(0.95) WITHIN GROUP (ORDER BY elapsed_ms)
    FROM recent WHERE state='completed') AS p95_dispatch_to_result_ms_24h,
  (SELECT count(*) FROM approval_delays) AS goal_approvals_24h,
  (SELECT percentile_cont(0.95) WITHIN GROUP (ORDER BY seconds) FROM approval_delays)
    AS p95_goal_approval_seconds_24h,
  (SELECT count(*) FROM watch_inbox WHERE delivered_at>=now()-interval '1 day') AS watch_notices_24h,
  (SELECT count(*) FROM task_goal_notifications WHERE created_at>=now()-interval '1 day')
    AS goal_notices_24h
FROM pending;
