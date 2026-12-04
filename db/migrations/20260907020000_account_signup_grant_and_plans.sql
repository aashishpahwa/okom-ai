/*
  # Signup credit grant, once per account

  SIGNUP_CREDIT_GRANT was applied to every workspace at creation, so an account could mint
  another round of free credits just by creating a second workspace. The grant is meant to
  welcome an account once, not to be farmable per workspace.

  `signup_credit_granted_at` moves that decision onto the account. `workspaces.create()`
  claims it with `UPDATE app_users ... WHERE signup_credit_granted_at IS NULL` inside the
  same transaction as the workspace insert, so only the caller that actually flips it from
  NULL goes on to credit anything -- two concurrent first-workspace requests for the same
  brand-new account cannot both win the race and double the grant.

  Existing accounts are backfilled from the earliest workspace they already own, so this
  ships without retroactively touching any workspace's balance: an account that already has
  a workspace looks like it already claimed the grant, and its next new workspace gets none.
  An account with no workspace yet is left untouched and still gets its grant on the first
  one it creates.
*/

ALTER TABLE app_users
  ADD COLUMN IF NOT EXISTS signup_credit_granted_at timestamptz;

UPDATE app_users u
SET signup_credit_granted_at = sub.first_created
FROM (
  SELECT m.user_id, min(w.created_at) AS first_created
  FROM workspace_members m
  JOIN workspaces w ON w.id = m.workspace_id
  WHERE m.role = 'owner'
  GROUP BY m.user_id
) sub
WHERE u.id = sub.user_id AND u.signup_credit_granted_at IS NULL;

/*
  # Plans

  A read-only catalog of what an account can be on: name, price, and what it buys. No
  payment integration sits behind this yet -- there is no checkout, no subscription state on
  a workspace, and nothing here changes what a workspace can do. The table exists so pricing
  lives in one place the product (and eventually a billing flow) can read from, rather than
  a hardcoded string in three UI locations.

  `credit_allowance` is what a plan grants each billing cycle, not a balance that
  accumulates -- unused monthly credits do not roll over. Enforcing that reset each cycle is
  a future billing job's job, not this migration's; today it only seeds the catalog.

  `topup_price_usd_per_1000` is null on Free: that plan has no purchase path, by design.
*/

CREATE TABLE IF NOT EXISTS plans (
  id                        uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  key                       text UNIQUE NOT NULL,
  name                      text NOT NULL,
  monthly_price_usd         numeric(10,2) NOT NULL,
  annual_price_usd          numeric(10,2),
  credit_allowance          integer NOT NULL,
  mailbox_limit             integer NOT NULL,
  topup_price_usd_per_1000  numeric(10,2),
  features                  jsonb NOT NULL DEFAULT '{}'::jsonb,
  description               text NOT NULL DEFAULT '',
  sort_order                integer NOT NULL DEFAULT 0,
  is_active                 boolean NOT NULL DEFAULT true,
  created_at                timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS plans_active_sort_idx ON plans (sort_order) WHERE is_active;

INSERT INTO plans
  (key, name, monthly_price_usd, credit_allowance, mailbox_limit,
   topup_price_usd_per_1000, description, sort_order, is_active)
VALUES
  ('free', 'Free', 0, 1000, 1, NULL,
   'One real campaign to see it work. Granted once per account.', 1, true),
  ('growth', 'Growth', 49, 10000, 1, 10,
   'About 250 leads a month, one mailbox, bring your own data vendors.', 2, true),
  ('scale', 'Scale', 199, 50000, 5, 10,
   'About 1,250 leads a month, five mailboxes, priority support.', 3, true)
ON CONFLICT (key) DO NOTHING;

-- Read-only reference data: every caller, signed in or not, can list plans; nothing on the
-- API surface writes to this table yet.
ALTER TABLE plans ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON plans FROM PUBLIC;
GRANT SELECT ON plans TO authenticated, anon;
DROP POLICY IF EXISTS "plans are public" ON plans;
CREATE POLICY "plans are public"
  ON plans FOR SELECT TO authenticated, anon
  USING (true);
