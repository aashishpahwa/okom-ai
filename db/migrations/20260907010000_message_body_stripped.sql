-- The classifier, the escalation check and the negotiator must never see quoted history:
-- Gmail's default reply glues the entire quoted original (footer included) back into the
-- body of the new message, so the sender's own outreach email's "Unsubscribe" footer was
-- being read as part of "the newest reply" and mislabeling it. `body_stripped` is that
-- text with quoted history and signature already removed by core/mail/quoting.py at
-- ingestion, stored once rather than re-derived by every reader. `body_html` keeps the
-- raw body as received, for display and audit.
ALTER TABLE messages ADD COLUMN IF NOT EXISTS body_stripped text NOT NULL DEFAULT '';
