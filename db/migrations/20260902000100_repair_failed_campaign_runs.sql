/*
  Close campaign runs left running by the old terminal-error path.

  Scope is deliberately narrow: only a campaign_run that is still `running` and already
  has a `failed` node_run is repaired.  Its owning campaign is brought to the same failed
  terminal state.  Completed, paused, cancelled and genuinely active runs are untouched.
*/

WITH affected_runs AS (
  SELECT run.id,
         (
           SELECT node.error
             FROM node_runs AS node
            WHERE node.run_id = run.id
              AND node.status = 'failed'
            ORDER BY node.finished_at DESC NULLS LAST, node.created_at DESC
            LIMIT 1
         ) AS node_error
    FROM campaign_runs AS run
   WHERE run.status = 'running'
     AND EXISTS (
       SELECT 1
         FROM node_runs AS node
        WHERE node.run_id = run.id
          AND node.status = 'failed'
     )
),
repaired_runs AS (
  UPDATE campaign_runs AS run
     SET status = 'failed',
         error = CASE
           WHEN run.error = '' THEN coalesce(
             nullif(affected.node_error, ''),
             'A campaign node failed before the run was finalized.'
           )
           ELSE run.error
         END,
         finished_at = coalesce(run.finished_at, now())
    FROM affected_runs AS affected
   WHERE run.id = affected.id
  RETURNING run.campaign_id, run.finished_at
)
UPDATE campaigns AS campaign
   SET status = 'failed',
       completed_at = coalesce(campaign.completed_at, repaired.finished_at)
  FROM repaired_runs AS repaired
 WHERE campaign.id = repaired.campaign_id;
