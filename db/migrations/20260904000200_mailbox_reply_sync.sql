/*
  # Reply sync state on mailboxes

  Replies are read from the customer's own mailbox over IMAP by the `inbox.sync` worker
  tick. The tick needs to remember where it got to, and the settings screen needs to
  show whether reading works, so a beginner can tell "no replies yet" from "replies are
  not being read".

  - `imap_last_uid`    — the highest IMAP UID already read. UIDs only go up within a
                          mailbox, so the next sync asks for everything above this and
                          never re-reads or touches the user's read/unread flags.
  - `imap_synced_at`   — last successful read.
  - `imap_last_error`  — '' when the last read worked; otherwise why it did not.
*/

ALTER TABLE mailboxes ADD COLUMN IF NOT EXISTS imap_last_uid bigint NOT NULL DEFAULT 0;
ALTER TABLE mailboxes ADD COLUMN IF NOT EXISTS imap_synced_at timestamptz;
ALTER TABLE mailboxes ADD COLUMN IF NOT EXISTS imap_last_error text NOT NULL DEFAULT '';

-- Dedupe on the RFC Message-ID of inbound mail, so a sync that is interrupted between
-- reading and bookkeeping cannot record the same reply twice.
CREATE UNIQUE INDEX IF NOT EXISTS idx_messages_inbound_message_id
  ON messages (workspace_id, message_id)
  WHERE direction = 'inbound' AND message_id <> '';
