/*
  # Rescale the credit: $0.01 becomes $0.0001

  Every price in `core/billing/pricing.py` resolves through `ceil()`, so the credit has to
  be finer than the cheapest thing worth metering. At $0.01 it was not. A typical LLM call
  in this product is about 2,000 input and 250 output tokens, which costs a fraction of a
  cent, so the `minimum` floor -- one credit per metered operation -- decided the price of
  every single one of them and the token rate never applied at all. Against real traffic
  that billed 415 calls at 830 credits where the rates themselves came to 25: a 33x
  overcharge, and worse the smaller the call, because a floor is a markup that grows as the
  thing it is charging for shrinks. Not one metered call in the database was ever large
  enough for its rate to matter; the break-even was 50,000 input tokens.

  Making the credit 100x smaller fixes it at the root rather than patching the symptom. The
  rates now carry the margin (see `LLM_MARGIN`), the floor goes back to being a rounding
  guard worth $0.0001, and a typical call prices within a few percent of its true cost.

  Nothing about what a workspace is owed changes here. Every stored figure is multiplied by
  100 so it keeps the same value in dollars; balances, ledger history, per-campaign spend
  and plan allowances all read 100x larger and buy exactly what they did before.

  ## Applying exactly once

  Multiplication is not idempotent, and CI re-applies the whole migration set against a
  database that already has it (it wipes `schema_migrations` to prove migrations re-run
  cleanly). A second pass would silently multiply every balance by 100 again. So the
  denomination itself is recorded, and the rescale is guarded on it: `billing_denomination`
  is seeded at the old $0.01 -- true both for an existing database and for a fresh one,
  where every migration before this seeds old-scale values -- and the update below runs
  only while it still says so.
*/

CREATE TABLE IF NOT EXISTS billing_denomination (
  singleton   boolean PRIMARY KEY DEFAULT true CHECK (singleton),
  credit_usd  numeric(12,8) NOT NULL,
  updated_at  timestamptz NOT NULL DEFAULT now()
);

-- Internal accounting reference, never read by an end-user role. Denied outright rather
-- than left to the local shim's default privileges, same as `schema_migrations`.
ALTER TABLE billing_denomination ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON billing_denomination FROM PUBLIC;

INSERT INTO billing_denomination (singleton, credit_usd)
VALUES (true, 0.01)
ON CONFLICT (singleton) DO NOTHING;

-- Credit magnitudes just grew by two orders of magnitude. The two columns still on int4
-- would take it, but not with room to spare for a workspace that buys in bulk.
ALTER TABLE agent_actions ALTER COLUMN credits_spent TYPE bigint;
ALTER TABLE plans ALTER COLUMN credit_allowance TYPE bigint;

DO $$
DECLARE
  current_usd numeric;
BEGIN
  SELECT credit_usd INTO current_usd FROM billing_denomination WHERE singleton;

  IF current_usd <> 0.01 THEN
    RAISE NOTICE 'Credit denomination is already %, skipping rescale.', current_usd;
    RETURN;
  END IF;

  -- The balance and the ledger that explains it, together in one transaction.
  UPDATE workspaces SET credit_balance = credit_balance * 100;
  UPDATE credit_ledger SET delta = delta * 100, balance_after = balance_after * 100;

  -- What was metered, and the per-campaign totals that summarise it.
  UPDATE usage_events SET credits = credits * 100;
  UPDATE campaigns SET spent_credits = spent_credits * 100,
                       budget_credits = budget_credits * 100;
  UPDATE campaign_blueprints SET estimated_credits = estimated_credits * 100;
  UPDATE node_runs SET credits_spent = credits_spent * 100;
  UPDATE agent_messages SET credits_spent = credits_spent * 100;
  UPDATE agent_actions SET credits_spent = credits_spent * 100;

  -- Catalog figures. The allowance is a credit count and scales; the top-up price is
  -- dollars per 1,000 credits, so it moves the other way to stay the same dollars.
  UPDATE plans SET credit_allowance = credit_allowance * 100,
                   topup_price_usd_per_1000 = topup_price_usd_per_1000 / 100;

  UPDATE billing_denomination
  SET credit_usd = 0.0001, updated_at = now()
  WHERE singleton;
END $$;
