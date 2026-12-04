/*
  # Mailboxes, sequences and sending

  Cold outreach lives or dies on deliverability, so the guards are in the schema rather
  than left to the application: per-mailbox daily caps, a warmup ramp, a suppression list
  that is checked before every send, and an unsubscribe token on every message.

  1. New tables
    - `mailboxes`       — the customer's own sending accounts (SMTP/IMAP now, OAuth later)
    - `sequences` / `sequence_steps` — created by an enroll_sequence node
    - `enrollments`     — a lead's progress through a sequence; next_run_at drives sending
    - `messages`        — every email out and in, with threading headers
    - `suppressions`    — never contact these again

  2. Security
    - Members read; the API and worker write under an owner role. Mailbox secrets are
      encrypted before they reach the database (core/security.py) and are never selected
      into any API response.
*/

-- ─── mailboxes ───────────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS mailboxes (
  id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  workspace_id   uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,

  provider       text NOT NULL DEFAULT 'smtp' CHECK (provider IN ('smtp', 'gmail', 'outlook')),
  email          text NOT NULL,
  display_name   text NOT NULL DEFAULT '',

  smtp_host      text NOT NULL DEFAULT '',
  smtp_port      integer NOT NULL DEFAULT 587,
  smtp_username  text NOT NULL DEFAULT '',
  -- Fernet ciphertext. The old back-office had a column named _encrypted holding
  -- plaintext; core/security.py exists so that cannot happen again.
  smtp_password_encrypted text NOT NULL DEFAULT '',
  smtp_use_tls   boolean NOT NULL DEFAULT true,

  imap_host      text NOT NULL DEFAULT '',
  imap_port      integer NOT NULL DEFAULT 993,

  oauth_refresh_token_encrypted text NOT NULL DEFAULT '',

  -- Deliverability controls.
  daily_cap      integer NOT NULL DEFAULT 40 CHECK (daily_cap BETWEEN 1 AND 500),
  sends_today    integer NOT NULL DEFAULT 0,
  sends_today_on date,
  -- A brand-new mailbox ramps up instead of blasting its full cap on day one.
  warmup_started_at timestamptz,
  warmup_daily_increment integer NOT NULL DEFAULT 5,

  status         text NOT NULL DEFAULT 'active'
                 CHECK (status IN ('active', 'paused', 'error')),
  last_error     text NOT NULL DEFAULT '',
  verified_at    timestamptz,

  created_at     timestamptz NOT NULL DEFAULT now(),
  updated_at     timestamptz NOT NULL DEFAULT now(),
  UNIQUE (workspace_id, email)
);

CREATE INDEX IF NOT EXISTS idx_mailboxes_workspace ON mailboxes (workspace_id, status);

DROP TRIGGER IF EXISTS mailboxes_updated_at ON mailboxes;
CREATE TRIGGER mailboxes_updated_at
  BEFORE UPDATE ON mailboxes
  FOR EACH ROW EXECUTE FUNCTION set_updated_at();

/*
  How many sends a mailbox has left today.

  Ramps linearly from the warmup increment on day one up to daily_cap, which is what a new
  domain needs to build reputation instead of tripping spam filters on its first campaign.
  Resets the counter when the stored date is not today, so no cron job is needed.
*/
CREATE OR REPLACE FUNCTION mailbox_remaining_today(mailbox uuid)
RETURNS integer
LANGUAGE plpgsql
AS $$
DECLARE
  row_data     mailboxes%ROWTYPE;
  allowed      integer;
  days_warming integer;
BEGIN
  SELECT * INTO row_data FROM mailboxes WHERE id = mailbox;
  IF NOT FOUND OR row_data.status <> 'active' THEN
    RETURN 0;
  END IF;

  allowed := row_data.daily_cap;

  IF row_data.warmup_started_at IS NOT NULL THEN
    days_warming := GREATEST(1, (CURRENT_DATE - row_data.warmup_started_at::date) + 1);
    allowed := LEAST(row_data.daily_cap, days_warming * row_data.warmup_daily_increment);
  END IF;

  IF row_data.sends_today_on IS DISTINCT FROM CURRENT_DATE THEN
    RETURN allowed;
  END IF;

  RETURN GREATEST(0, allowed - row_data.sends_today);
END;
$$;

/*
  Claim one send slot, or return false when the mailbox is out of budget for today.

  The guard is in the UPDATE's WHERE clause for the same reason credit debits are: two
  workers sending concurrently must not both pass a check-then-increment.
*/
CREATE OR REPLACE FUNCTION mailbox_claim_send(mailbox uuid)
RETURNS boolean
LANGUAGE plpgsql
AS $$
DECLARE
  allowed integer;
  claimed integer;
BEGIN
  -- Today's ceiling, resolved once. Comparing against `allowed` is what makes the UPDATE's
  -- WHERE a real guard; comparing against remaining-plus-current would always be true.
  SELECT CASE
           WHEN m.status <> 'active' THEN 0
           WHEN m.warmup_started_at IS NULL THEN m.daily_cap
           ELSE LEAST(
                  m.daily_cap,
                  GREATEST(1, (CURRENT_DATE - m.warmup_started_at::date) + 1)
                    * m.warmup_daily_increment
                )
         END
    INTO allowed
  FROM mailboxes m
  WHERE m.id = mailbox;

  IF allowed IS NULL OR allowed <= 0 THEN
    RETURN false;
  END IF;

  UPDATE mailboxes
  SET sends_today = CASE
        WHEN sends_today_on IS DISTINCT FROM CURRENT_DATE THEN 1
        ELSE sends_today + 1
      END,
      sends_today_on = CURRENT_DATE
  WHERE id = mailbox
    AND status = 'active'
    AND (sends_today_on IS DISTINCT FROM CURRENT_DATE OR sends_today < allowed);

  GET DIAGNOSTICS claimed = ROW_COUNT;
  RETURN claimed > 0;
END;
$$;

-- ─── sequences ───────────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS sequences (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  workspace_id  uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
  campaign_id   uuid NOT NULL REFERENCES campaigns(id) ON DELETE CASCADE,
  -- The enroll_sequence node that owns this sequence.
  node_id       text NOT NULL DEFAULT '',
  name          text NOT NULL DEFAULT '',
  mailbox_id    uuid REFERENCES mailboxes(id) ON DELETE SET NULL,
  created_at    timestamptz NOT NULL DEFAULT now(),
  updated_at    timestamptz NOT NULL DEFAULT now(),
  UNIQUE (campaign_id, node_id)
);

DROP TRIGGER IF EXISTS sequences_updated_at ON sequences;
CREATE TRIGGER sequences_updated_at
  BEFORE UPDATE ON sequences
  FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE TABLE IF NOT EXISTS sequence_steps (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  sequence_id   uuid NOT NULL REFERENCES sequences(id) ON DELETE CASCADE,
  step_number   integer NOT NULL,
  label         text NOT NULL DEFAULT '',
  delay_days    integer NOT NULL DEFAULT 0,
  -- Emails are written per recipient at send time from this instruction plus the lead's
  -- researched fields, which is why there is a prompt here and not a body template.
  prompt        text NOT NULL DEFAULT '',
  subject_hint  text NOT NULL DEFAULT '',
  created_at    timestamptz NOT NULL DEFAULT now(),
  UNIQUE (sequence_id, step_number)
);

-- ─── enrollments ─────────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS enrollments (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  workspace_id  uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
  sequence_id   uuid NOT NULL REFERENCES sequences(id) ON DELETE CASCADE,
  lead_id       uuid NOT NULL REFERENCES leads(id) ON DELETE CASCADE,

  current_step  integer NOT NULL DEFAULT 0,
  -- The whole reason a sequence can span weeks without anything running: a timestamp.
  next_run_at   timestamptz NOT NULL DEFAULT now(),
  status        text NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'completed', 'replied', 'bounced',
                                  'unsubscribed', 'paused', 'failed')),
  -- Set when a reply arrives, so no further steps go out to someone who answered.
  stopped_reason text NOT NULL DEFAULT '',

  created_at    timestamptz NOT NULL DEFAULT now(),
  updated_at    timestamptz NOT NULL DEFAULT now(),
  UNIQUE (sequence_id, lead_id)
);

CREATE INDEX IF NOT EXISTS idx_enrollments_due
  ON enrollments (next_run_at)
  WHERE status = 'active';

DROP TRIGGER IF EXISTS enrollments_updated_at ON enrollments;
CREATE TRIGGER enrollments_updated_at
  BEFORE UPDATE ON enrollments
  FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- ─── messages ────────────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS messages (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  workspace_id  uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
  campaign_id   uuid REFERENCES campaigns(id) ON DELETE CASCADE,
  enrollment_id uuid REFERENCES enrollments(id) ON DELETE SET NULL,
  lead_id       uuid REFERENCES leads(id) ON DELETE SET NULL,
  mailbox_id    uuid REFERENCES mailboxes(id) ON DELETE SET NULL,

  direction     text NOT NULL DEFAULT 'outbound' CHECK (direction IN ('outbound', 'inbound')),
  step_number   integer NOT NULL DEFAULT 0,

  to_email      text NOT NULL DEFAULT '',
  from_email    text NOT NULL DEFAULT '',
  subject       text NOT NULL DEFAULT '',
  body_html     text NOT NULL DEFAULT '',

  -- RFC 5322 threading, so follow-ups land in the same conversation rather than as
  -- unrelated mail. Replying in-thread materially improves reply rates.
  message_id    text NOT NULL DEFAULT '',
  in_reply_to   text NOT NULL DEFAULT '',
  thread_id     text NOT NULL DEFAULT '',

  status        text NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'sent', 'failed', 'bounced', 'received')),
  error         text NOT NULL DEFAULT '',
  -- Per-message token in the unsubscribe link, so opting out needs no login.
  unsubscribe_token text NOT NULL DEFAULT '',

  sent_at       timestamptz,
  opened_at     timestamptz,
  replied_at    timestamptz,
  created_at    timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_messages_campaign ON messages (campaign_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_messages_enrollment ON messages (enrollment_id, step_number);
CREATE INDEX IF NOT EXISTS idx_messages_thread ON messages (thread_id) WHERE thread_id <> '';
CREATE UNIQUE INDEX IF NOT EXISTS idx_messages_unsub_token
  ON messages (unsubscribe_token) WHERE unsubscribe_token <> '';

-- ─── suppressions ────────────────────────────────────────────────────────────
-- Checked before every send. An address here is never contacted again by this workspace,
-- whatever any campaign says.

CREATE TABLE IF NOT EXISTS suppressions (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  workspace_id  uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
  email         text NOT NULL DEFAULT '',
  domain        text NOT NULL DEFAULT '',
  reason        text NOT NULL DEFAULT 'manual'
                CHECK (reason IN ('unsubscribed', 'bounced', 'complained', 'manual')),
  note          text NOT NULL DEFAULT '',
  created_at    timestamptz NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_suppressions_email
  ON suppressions (workspace_id, lower(email)) WHERE email <> '';
CREATE UNIQUE INDEX IF NOT EXISTS idx_suppressions_domain
  ON suppressions (workspace_id, lower(domain)) WHERE domain <> '';

/*
  Is this address suppressed for this workspace?

  Matches the exact address and its domain, so blocking a whole company after one angry
  reply is a single row.
*/
CREATE OR REPLACE FUNCTION is_suppressed(ws_id uuid, addr text)
RETURNS boolean
LANGUAGE sql
STABLE
AS $$
  SELECT EXISTS (
    SELECT 1 FROM suppressions
    WHERE workspace_id = ws_id
      AND (
        (email <> '' AND lower(email) = lower(addr))
        OR (domain <> '' AND lower(domain) = lower(split_part(addr, '@', 2)))
      )
  );
$$;

-- ─── RLS ─────────────────────────────────────────────────────────────────────

ALTER TABLE mailboxes      ENABLE ROW LEVEL SECURITY;
ALTER TABLE sequences      ENABLE ROW LEVEL SECURITY;
ALTER TABLE sequence_steps ENABLE ROW LEVEL SECURITY;
ALTER TABLE enrollments    ENABLE ROW LEVEL SECURITY;
ALTER TABLE messages       ENABLE ROW LEVEL SECURITY;
ALTER TABLE suppressions   ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "members manage mailboxes" ON mailboxes;
CREATE POLICY "members manage mailboxes" ON mailboxes FOR ALL TO authenticated
  USING (is_member(workspace_id)) WITH CHECK (is_member(workspace_id));

DROP POLICY IF EXISTS "members read sequences" ON sequences;
CREATE POLICY "members read sequences" ON sequences FOR SELECT TO authenticated
  USING (is_member(workspace_id));

DROP POLICY IF EXISTS "members read sequence steps" ON sequence_steps;
CREATE POLICY "members read sequence steps" ON sequence_steps FOR SELECT TO authenticated
  USING (EXISTS (SELECT 1 FROM sequences s
                 WHERE s.id = sequence_steps.sequence_id AND is_member(s.workspace_id)));

DROP POLICY IF EXISTS "members read enrollments" ON enrollments;
CREATE POLICY "members read enrollments" ON enrollments FOR SELECT TO authenticated
  USING (is_member(workspace_id));

DROP POLICY IF EXISTS "members read messages" ON messages;
CREATE POLICY "members read messages" ON messages FOR SELECT TO authenticated
  USING (is_member(workspace_id));

DROP POLICY IF EXISTS "members manage suppressions" ON suppressions;
CREATE POLICY "members manage suppressions" ON suppressions FOR ALL TO authenticated
  USING (is_member(workspace_id)) WITH CHECK (is_member(workspace_id));

-- ─── Grants ──────────────────────────────────────────────────────────────────

GRANT SELECT, INSERT, UPDATE, DELETE ON mailboxes TO authenticated;
GRANT SELECT, INSERT, UPDATE, DELETE ON suppressions TO authenticated;
GRANT SELECT ON sequences TO authenticated;
GRANT SELECT ON sequence_steps TO authenticated;
GRANT SELECT ON enrollments TO authenticated;
GRANT SELECT ON messages TO authenticated;
