/*
  # Operator flag

  The closed beta was run entirely from `scripts/beta_invite.py`, which meant minting an
  invite required shell access to the box the API runs on. That is fine for one founder
  and wrong for anyone else, so the same three operations are moving into the product.

  Admin is a flag on the identity mirror rather than a role table: there is exactly one
  privilege in the system today (operate the beta list), and a table of one row per person
  with one boolean in it is a role table with extra steps. When a second privilege appears,
  this becomes a role column and the check becomes a comparison.

  Nobody is an admin by default, including the first user. `scripts/admin.py grant` is the
  bootstrap, deliberately still a CLI: the ability to hand out access is not something a
  web form should be able to grant to its own caller.
*/

ALTER TABLE app_users
  ADD COLUMN IF NOT EXISTS is_admin boolean NOT NULL DEFAULT false;

-- The admin console lists every request; the flag is read on every authenticated request,
-- so keep the lookup off a sequential scan once the table is not tiny.
CREATE INDEX IF NOT EXISTS app_users_is_admin_idx ON app_users (is_admin) WHERE is_admin;
