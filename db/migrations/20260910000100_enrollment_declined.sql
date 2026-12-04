-- A run ends with everyone it found held ('paused'), and a person now approves or declines
-- each of them before anything is sent. 'declined' is that second answer: nobody was
-- written to, and nobody will be. It is terminal. `enrol` is ON CONFLICT DO NOTHING, so
-- running the campaign again cannot quietly enrol a declined person a second time.
ALTER TABLE enrollments DROP CONSTRAINT IF EXISTS enrollments_status_check;
ALTER TABLE enrollments ADD CONSTRAINT enrollments_status_check
  CHECK (status IN ('active', 'completed', 'replied', 'bounced',
                    'unsubscribed', 'paused', 'failed', 'declined'));

-- The dashboard, the campaign list and the campaign page all ask "who is waiting for a
-- yes". Held rows are a handful at a time, so a partial index keeps that one small scan.
CREATE INDEX IF NOT EXISTS idx_enrollments_held
  ON enrollments (workspace_id, sequence_id)
  WHERE status = 'paused';
