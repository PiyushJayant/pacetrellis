-- Read-only aggregate snapshot for an authorized operator on an isolated database.
-- Current inventory plus the last 24 hours of retained jobs and approval receipts.
-- No row identifiers, free text, preference values, or metric labels per user.
WITH approval_delays AS (
  SELECT extract(epoch FROM accepted.created_at - proposed.created_at) AS seconds
  FROM task_goal_receipts accepted JOIN task_goal_receipts proposed
    ON proposed.goal_id=accepted.goal_id AND proposed.operation='propose'
    AND proposed.result->>'approval_id'=accepted.payload->>'approval_id'
  WHERE accepted.operation='approve' AND accepted.created_at>=now()-interval '1 day'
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
  (SELECT count(*) FROM dispatch_jobs WHERE state='queued') AS queued_jobs,
  (SELECT max(extract(epoch FROM now()-created_at)) FROM dispatch_jobs WHERE state='queued')
    AS oldest_pending_seconds,
  (SELECT count(*) FROM recent) AS jobs_24h,
  (SELECT count(*) FROM recent WHERE state='failed') AS failed_jobs_24h,
  (SELECT avg((attempts>1)::int) FROM recent) AS reissued_fraction_24h,
  (SELECT percentile_cont(0.95) WITHIN GROUP (ORDER BY elapsed_ms)
    FROM recent WHERE state='completed') AS p95_dispatch_to_result_ms_24h,
  (SELECT count(*) FROM approval_delays) AS approvals_24h,
  (SELECT percentile_cont(0.95) WITHIN GROUP (ORDER BY seconds) FROM approval_delays)
    AS p95_approval_seconds_24h,
  (SELECT count(*) FROM watch_inbox WHERE delivered_at>=now()-interval '1 day') AS watch_notices_24h,
  (SELECT count(*) FROM task_goal_notifications WHERE created_at>=now()-interval '1 day')
    AS goal_notices_24h;
