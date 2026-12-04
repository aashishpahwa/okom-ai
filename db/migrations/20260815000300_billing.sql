/*
  # Credits and usage metering

  We supply the provider API keys, so metering is a v1 requirement rather than a later
  feature: without it, one runaway campaign bills the platform owner directly.

  1. New tables
    - `credit_ledger` — append-only record of every grant and debit
    - `usage_events`  — what was actually called (provider, operation, units), for
                        per-campaign cost attribution and for tuning the pricing table

  2. Functions
    - `grant_credits()` / `debit_credits()` — the only supported way to move credits.
      Both maintain workspaces.credit_balance in the same transaction as the ledger row,
      so the denormalised balance can never drift from the ledger.

  3. Concurrency
    - debit_credits() guards with `WHERE credit_balance - amount >= floor` on the UPDATE
      itself. The row lock that UPDATE takes serialises concurrent debits, so N workers
      spending the last credits at once cannot drive a workspace negative. This is why
      spending must not be done as SELECT-then-UPDATE in application code.
*/

CREATE TABLE IF NOT EXISTS credit_ledger (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  workspace_id  uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
  -- Positive for grants and refunds, negative for spend.
  delta         bigint NOT NULL,
  balance_after bigint NOT NULL,
  reason        text NOT NULL,
  ref_type      text NOT NULL DEFAULT '',
  ref_id        uuid,
  metadata      jsonb NOT NULL DEFAULT '{}',
  created_at    timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_credit_ledger_workspace
  ON credit_ledger (workspace_id, created_at DESC);

CREATE TABLE IF NOT EXISTS usage_events (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  workspace_id  uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
  campaign_id   uuid,
  node_id       text NOT NULL DEFAULT '',

  provider      text NOT NULL,             -- 'anthropic' | 'tavily' | 'reoon' | ...
  operation     text NOT NULL,             -- 'chat' | 'search' | 'verify' | ...
  units         numeric(14,4) NOT NULL DEFAULT 0,   -- tokens, searches, lookups
  unit_kind     text NOT NULL DEFAULT '',
  credits       bigint NOT NULL DEFAULT 0,
  metadata      jsonb NOT NULL DEFAULT '{}',
  created_at    timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_usage_events_workspace
  ON usage_events (workspace_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_usage_events_campaign
  ON usage_events (campaign_id, created_at DESC);

/*
  Add credits. Used for the signup grant, purchases, and refunds when a metered call fails
  after being charged.
*/
CREATE OR REPLACE FUNCTION grant_credits(
  ws_id     uuid,
  amount    bigint,
  reason    text,
  ref_type  text DEFAULT '',
  ref_id    uuid DEFAULT NULL,
  metadata  jsonb DEFAULT '{}'
)
RETURNS bigint
LANGUAGE plpgsql
AS $$
DECLARE
  new_balance bigint;
BEGIN
  IF amount <= 0 THEN
    RAISE EXCEPTION 'grant_credits requires a positive amount, got %', amount;
  END IF;

  UPDATE workspaces
  SET credit_balance = credit_balance + amount
  WHERE id = ws_id
  RETURNING credit_balance INTO new_balance;

  IF new_balance IS NULL THEN
    RAISE EXCEPTION 'workspace % not found', ws_id;
  END IF;

  INSERT INTO credit_ledger (workspace_id, delta, balance_after, reason, ref_type, ref_id, metadata)
  VALUES (ws_id, amount, new_balance, reason, ref_type, ref_id, metadata);

  RETURN new_balance;
END;
$$;

/*
  Spend credits. Returns the new balance, or NULL when the workspace cannot afford it —
  callers translate NULL into an InsufficientCredits error and skip the provider call.

  The balance guard lives in the UPDATE's WHERE clause on purpose. Checking the balance in
  application code and then updating is a lost-update race: four workers each reading a
  balance of 10 and each spending 10 would all pass the check.
*/
CREATE OR REPLACE FUNCTION debit_credits(
  ws_id     uuid,
  amount    bigint,
  reason    text,
  ref_type  text DEFAULT '',
  ref_id    uuid DEFAULT NULL,
  floor     bigint DEFAULT 0,
  metadata  jsonb DEFAULT '{}'
)
RETURNS bigint
LANGUAGE plpgsql
AS $$
DECLARE
  new_balance bigint;
BEGIN
  IF amount < 0 THEN
    RAISE EXCEPTION 'debit_credits requires a non-negative amount, got %', amount;
  END IF;

  IF amount = 0 THEN
    SELECT credit_balance INTO new_balance FROM workspaces WHERE id = ws_id;
    RETURN new_balance;
  END IF;

  UPDATE workspaces
  SET credit_balance = credit_balance - amount
  WHERE id = ws_id
    AND credit_balance - amount >= floor
  RETURNING credit_balance INTO new_balance;

  -- No row updated: either the workspace does not exist or it cannot afford this.
  IF new_balance IS NULL THEN
    RETURN NULL;
  END IF;

  INSERT INTO credit_ledger (workspace_id, delta, balance_after, reason, ref_type, ref_id, metadata)
  VALUES (ws_id, -amount, new_balance, reason, ref_type, ref_id, metadata);

  RETURN new_balance;
END;
$$;

ALTER TABLE credit_ledger ENABLE ROW LEVEL SECURITY;
ALTER TABLE usage_events  ENABLE ROW LEVEL SECURITY;

-- Both are read-only to users; every write goes through the functions above under the
-- service role. A user who could INSERT into credit_ledger could grant themselves credit.
DROP POLICY IF EXISTS "members read their ledger" ON credit_ledger;
CREATE POLICY "members read their ledger"
  ON credit_ledger FOR SELECT TO authenticated
  USING (is_member(workspace_id));

DROP POLICY IF EXISTS "members read their usage" ON usage_events;
CREATE POLICY "members read their usage"
  ON usage_events FOR SELECT TO authenticated
  USING (is_member(workspace_id));

-- ─── Grants ──────────────────────────────────────────────────────────────────
-- Deliberately SELECT only. A user who could INSERT into credit_ledger could mint credits,
-- so the write path is the SECURITY-checked functions under an owner role, nothing else.

GRANT SELECT ON credit_ledger TO authenticated;
GRANT SELECT ON usage_events TO authenticated;
