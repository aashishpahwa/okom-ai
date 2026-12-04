-- What Okom learns about a mail domain, and about an address it has actually written to.
--
-- Neither table carries a workspace_id, on purpose. A domain's mail provider, whether it
-- accepts unknown recipients, and which address pattern its staff use are facts about
-- acme.com, not about anyone at Acme, and re-learning them per tenant would mean every
-- workspace pays the same probes and none of them benefits from the last one's sends.
--
-- address_outcomes is the one place a person-level fact crosses tenants, and it is stored
-- as an HMAC of the address (core.security.address_fingerprint), never the address: a
-- bounce for one customer is a bounce for the next, and the row cannot be read back into
-- a mailing list. See docs/EMAIL_FINDING.md, section 7.

CREATE TABLE IF NOT EXISTS domain_profiles (
  domain        text PRIMARY KEY,
  -- google | microsoft | proofpoint | mimecast | barracuda | ironport | zoho | other | none
  provider      text NOT NULL DEFAULT 'other',
  mx            jsonb NOT NULL DEFAULT '[]'::jsonb,
  -- NULL until a random-mailbox probe has been possible. true means the server takes
  -- every address, so a RCPT TO answer says nothing about one mailbox.
  catch_all     boolean,
  -- The SMTP code the random-mailbox probe got, e.g. 550 for a domain that says no.
  negative_code integer NOT NULL DEFAULT 0,
  -- {"first.last": 3, "flast": 1}: distinct delivered or replied addresses per pattern.
  patterns      jsonb NOT NULL DEFAULT '{}'::jsonb,
  resolved_at   timestamptz,
  probed_at     timestamptz,
  probe_error   text NOT NULL DEFAULT '',
  created_at    timestamptz NOT NULL DEFAULT now(),
  updated_at    timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS address_outcomes (
  fingerprint   text PRIMARY KEY,
  domain        text NOT NULL,
  -- delivered: accepted and not bounced within the confirmation window.
  -- bounced: the receiving server said the mailbox does not exist.
  -- replied: a person answered from it.
  outcome       text NOT NULL CHECK (outcome IN ('delivered', 'bounced', 'replied')),
  -- The pattern the address matched for the person it was sent to, when known.
  pattern       text NOT NULL DEFAULT '',
  smtp_code     integer NOT NULL DEFAULT 0,
  seen_at       timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS address_outcomes_domain_idx ON address_outcomes (domain);

-- Stamped by the hourly delivery sweep once a sent message has gone 72 hours without a
-- bounce, so each message is read once. The partial index is the sweep's whole scan.
ALTER TABLE messages ADD COLUMN IF NOT EXISTS delivery_confirmed_at timestamptz;
CREATE INDEX IF NOT EXISTS messages_unconfirmed_sent_idx
  ON messages (sent_at)
  WHERE direction = 'outbound' AND status = 'sent' AND delivery_confirmed_at IS NULL;
