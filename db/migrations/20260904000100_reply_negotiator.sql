/*
  # Reply classification and the negotiator

  Inbound mail used to be stored and shown, never acted on. This migration gives the reply
  pipeline the columns it needs and nothing else: a label per inbound message, a flag for
  replies a human must handle, a scheduling column so an agent-drafted reply rides the
  same send loop (caps, windows, suppression) as a sequence step, and a per-workspace
  opt-in for sending drafts without review.

  1. `messages`
    - `reply_label`       — interested / objection / not_now / wrong_person / out_of_office /
                            unsubscribe / bounce. NULL until classified.
    - `reply_escalation`  — '' or the reason a human must answer instead: legal, refund,
                            anger, budget, pricing.
    - `reply_labeled_at`
    - `reply_to_message_id` — for an outbound reply, the inbound row it answers
    - `scheduled_at`      — a 'pending' outbound row is due when this passes; the send
                            tick claims by it exactly as it claims enrolments

  2. `approvals.kind` gains 'reply_draft'. The payload carries the draft; approving it
     schedules the send.

  3. `workspaces.reply_auto_send_labels` — labels the workspace has opted into sending
     without a human reading the draft first. Empty by default: every draft is reviewed.
*/

-- ─── messages ────────────────────────────────────────────────────────────────

ALTER TABLE messages ADD COLUMN IF NOT EXISTS reply_label text;
ALTER TABLE messages ADD COLUMN IF NOT EXISTS reply_escalation text NOT NULL DEFAULT '';
ALTER TABLE messages ADD COLUMN IF NOT EXISTS reply_labeled_at timestamptz;
ALTER TABLE messages ADD COLUMN IF NOT EXISTS reply_to_message_id uuid
  REFERENCES messages(id) ON DELETE SET NULL;
ALTER TABLE messages ADD COLUMN IF NOT EXISTS scheduled_at timestamptz;

ALTER TABLE messages DROP CONSTRAINT IF EXISTS messages_reply_label_check;
ALTER TABLE messages ADD CONSTRAINT messages_reply_label_check
  CHECK (reply_label IS NULL OR reply_label IN (
    'interested', 'objection', 'not_now', 'wrong_person', 'out_of_office',
    'unsubscribe', 'bounce'
  ));

-- The sweep that catches inbound rows nothing queued: small by construction, because a
-- row leaves it the moment it is labeled or escalated.
CREATE INDEX IF NOT EXISTS idx_messages_unclassified
  ON messages (created_at)
  WHERE direction = 'inbound' AND reply_label IS NULL AND reply_escalation = '';

-- Pending outbound replies the send tick claims by due time.
CREATE INDEX IF NOT EXISTS idx_messages_scheduled
  ON messages (scheduled_at)
  WHERE direction = 'outbound' AND status = 'pending' AND scheduled_at IS NOT NULL;

-- ─── approvals ───────────────────────────────────────────────────────────────

ALTER TABLE approvals DROP CONSTRAINT IF EXISTS approvals_kind_check;
ALTER TABLE approvals ADD CONSTRAINT approvals_kind_check
  CHECK (kind IN ('lead_selection', 'blueprint_change', 'send_approval', 'reply_draft'));

-- ─── workspaces ──────────────────────────────────────────────────────────────

ALTER TABLE workspaces ADD COLUMN IF NOT EXISTS reply_auto_send_labels text[]
  NOT NULL DEFAULT '{}';

ALTER TABLE workspaces DROP CONSTRAINT IF EXISTS workspaces_reply_auto_send_labels_check;
ALTER TABLE workspaces ADD CONSTRAINT workspaces_reply_auto_send_labels_check
  CHECK (reply_auto_send_labels <@ ARRAY['interested', 'objection', 'not_now']::text[]);
