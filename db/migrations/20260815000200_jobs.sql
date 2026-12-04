/*
  # Durable job queue

  The campaign engine. LangGraph runs the reasoning inside a node; this table runs the
  campaign, because a sequence that waits nine days for a follow-up cannot live in an
  in-process agent runtime. A multi-week delay here is just `run_at` in the future.

  Claimed with SELECT ... FOR UPDATE SKIP LOCKED so N workers can drain one queue without
  locking each other out and without ever handing the same job to two workers.

  1. New tables
    - `jobs` — the queue itself

  2. Reliability
    - `attempts` / `max_attempts` with exponential backoff, then status 'dead'
    - `locked_at` + a reaper (`reclaim_stalled_jobs`) so a worker that dies mid-job does
      not strand work forever
    - `dedupe_key` prevents the same logical job being enqueued twice

  3. Security
    - Members may read (the run monitor shows queue state); only the service role writes.
*/

CREATE TABLE IF NOT EXISTS jobs (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  workspace_id  uuid REFERENCES workspaces(id) ON DELETE CASCADE,

  kind          text NOT NULL,
  payload       jsonb NOT NULL DEFAULT '{}',

  status        text NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'running', 'completed', 'failed', 'dead')),
  priority      smallint NOT NULL DEFAULT 0,

  run_at        timestamptz NOT NULL DEFAULT now(),
  attempts      smallint NOT NULL DEFAULT 0,
  max_attempts  smallint NOT NULL DEFAULT 5,

  locked_by     text,
  locked_at     timestamptz,

  last_error    text NOT NULL DEFAULT '',
  result        jsonb,

  -- Two enqueues of the same logical work collapse to one row. Nullable: most jobs do
  -- not need it, and NULLs do not collide in a unique index.
  dedupe_key    text,

  created_at    timestamptz NOT NULL DEFAULT now(),
  updated_at    timestamptz NOT NULL DEFAULT now(),
  completed_at  timestamptz
);

-- The claim query's index. Partial, because pending rows are the only ones ever scanned
-- and completed jobs accumulate indefinitely.
CREATE INDEX IF NOT EXISTS idx_jobs_claim
  ON jobs (priority DESC, run_at)
  WHERE status = 'pending';

CREATE INDEX IF NOT EXISTS idx_jobs_reaper
  ON jobs (locked_at)
  WHERE status = 'running';

CREATE INDEX IF NOT EXISTS idx_jobs_workspace ON jobs (workspace_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_jobs_kind ON jobs (kind, status);

CREATE UNIQUE INDEX IF NOT EXISTS idx_jobs_dedupe
  ON jobs (dedupe_key)
  WHERE dedupe_key IS NOT NULL AND status IN ('pending', 'running');

DROP TRIGGER IF EXISTS jobs_updated_at ON jobs;
CREATE TRIGGER jobs_updated_at
  BEFORE UPDATE ON jobs
  FOR EACH ROW EXECUTE FUNCTION set_updated_at();

/*
  Return stalled jobs to the queue.

  A worker that is OOM-killed mid-job leaves its row in 'running' with a stale lock. Without
  this, that work is lost silently — the worst failure mode for a campaign that is meant to
  send email next Tuesday. Called periodically by the worker supervisor.

  Jobs that have exhausted max_attempts go to 'dead' rather than looping forever.
*/
CREATE OR REPLACE FUNCTION reclaim_stalled_jobs(ttl_seconds integer DEFAULT 300)
RETURNS integer
LANGUAGE plpgsql
AS $$
DECLARE
  reclaimed integer;
BEGIN
  WITH stalled AS (
    SELECT id FROM jobs
    WHERE status = 'running'
      AND locked_at < now() - make_interval(secs => ttl_seconds)
    FOR UPDATE SKIP LOCKED
  )
  UPDATE jobs j
  SET status     = CASE WHEN j.attempts >= j.max_attempts THEN 'dead' ELSE 'pending' END,
      locked_by  = NULL,
      locked_at  = NULL,
      run_at     = now(),
      last_error = 'Reclaimed after worker stall'
  FROM stalled
  WHERE j.id = stalled.id;

  GET DIAGNOSTICS reclaimed = ROW_COUNT;
  RETURN reclaimed;
END;
$$;

ALTER TABLE jobs ENABLE ROW LEVEL SECURITY;

-- Read-only for members. All writes go through the service role in the worker and API,
-- so there is intentionally no INSERT/UPDATE/DELETE policy for authenticated users.
DROP POLICY IF EXISTS "members read their jobs" ON jobs;
CREATE POLICY "members read their jobs"
  ON jobs FOR SELECT TO authenticated
  USING (workspace_id IS NOT NULL AND is_member(workspace_id));

-- ─── Grants ──────────────────────────────────────────────────────────────────
-- Read-only: the queue is written exclusively by the API and worker.

GRANT SELECT ON jobs TO authenticated;
