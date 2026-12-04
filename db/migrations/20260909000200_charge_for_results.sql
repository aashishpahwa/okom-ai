/*
  # Charge for results, not for operations

  Until now a workspace was debited for every vendor call the campaign made: a search, a
  token, a verification. That bills the customer for our implementation. It also bills them
  for our failures -- a research pass that finds nothing costs them exactly as much as one
  that finds a decision maker -- and it makes the invoice a function of how the product
  happens to be built rather than of what it delivered.

  The unit of value this product actually delivers is a **contact**: a lead with a
  deliverable address that the customer did not have and could not easily get. So that is
  what is charged for, once, when it is first found.

  ## What moves

  - `result_events` is the append-only record of every billable outcome. The unique index on
    (workspace, result, lead) is the whole idempotency story: a resumed campaign re-running
    its contact-finding node cannot charge twice for the same lead, and does not need to
    know it is a re-run to avoid it.

  - `campaigns.cost_credits` is what a campaign cost *us* in vendor calls.
    `campaigns.spent_credits` becomes what the customer was actually charged. Two different
    questions that were previously one number, which is why margin was invisible.

  Metering does not go away and is not reduced -- `usage_events` still records every call at
  its full price. It stops touching the balance and starts feeding `cost_credits`, so
  `/admin/usage` can still answer what a result costs to produce. Losing that would leave
  the result price with nothing to be set from.

  ## The obvious hole, and the guard

  If vendor work no longer debits, a campaign that produces no contacts runs on someone
  else's money indefinitely. `budget_guard` gains a ceiling: unbilled cost may exceed what a
  campaign has earned only up to a grace amount, and after that only by a multiple. That is
  the price of the cleaner billing model and it is deliberately explicit rather than
  implicit in the balance running out.
*/

CREATE TABLE IF NOT EXISTS result_events (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  workspace_id  uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
  campaign_id   uuid,
  -- Null for a result that is not about one lead. None exist yet; the column is nullable
  -- so adding one later does not need a second table.
  lead_id       uuid,
  result        text NOT NULL,
  credits       bigint NOT NULL DEFAULT 0,
  metadata      jsonb NOT NULL DEFAULT '{}',
  created_at    timestamptz NOT NULL DEFAULT now()
);

-- The idempotency guarantee. Postgres treats NULLs as distinct, so this constrains
-- per-lead results only, which is exactly the intent.
CREATE UNIQUE INDEX IF NOT EXISTS result_events_once_per_lead
  ON result_events (workspace_id, result, lead_id)
  WHERE lead_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_result_events_workspace
  ON result_events (workspace_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_result_events_campaign
  ON result_events (campaign_id, created_at DESC);

ALTER TABLE campaigns
  ADD COLUMN IF NOT EXISTS cost_credits bigint NOT NULL DEFAULT 0;

/*
  Historical `spent_credits` was operation cost, which is what `cost_credits` now means.
  Move it rather than leaving it to read as customer charges that never happened.

  Guarded on `cost_credits` still being zero everywhere, so re-applying this migration --
  which CI does, against a database that already has it -- cannot double-count. A campaign
  legitimately at zero cost is unaffected either way.
*/
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM campaigns WHERE cost_credits <> 0) THEN
    UPDATE campaigns SET cost_credits = spent_credits, spent_credits = 0
    WHERE spent_credits <> 0;
  END IF;
END $$;
