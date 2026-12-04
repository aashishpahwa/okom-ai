/*
  Let the owner role SET ROLE to `authenticated` and `anon`.

  PostgreSQL 16 split role membership into three independent options — ADMIN, INHERIT and
  SET. When a non-superuser creates a role it receives ADMIN but explicitly *not* SET, so
  the creator can administer the role without silently acquiring its privileges. That is a
  good default, and it means `20260815000050_identity.sql` leaves the owner able to grant
  `authenticated` to others but unable to become it.

  Nothing in the application does this: the API connects as owner and enforces tenancy in
  the repository layer. The RLS policies are the layer underneath that, and the only way to
  prove they work is to run a query *as* `authenticated` — which is what tests/test_tenancy.py
  does with `SET LOCAL ROLE authenticated`.

  On CI this never surfaced, because CI connects as `postgres`, a superuser, which may SET
  ROLE to anything. On Neon the owner (`neondb_owner`) is not a superuser, so the same tests
  failed there and the policies went unverified on the deployment target that matters.

  Granted to CURRENT_USER rather than a hardcoded name because the owner differs by
  environment: `postgres` locally and in CI, `neondb_owner` on Neon.
*/

DO $$
BEGIN
  -- Re-runnable: GRANT is idempotent, and the guard keeps this from failing on a database
  -- where the roles somehow do not exist yet.
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
    EXECUTE format('GRANT authenticated TO %I WITH SET TRUE', CURRENT_USER);
  END IF;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
    EXECUTE format('GRANT anon TO %I WITH SET TRUE', CURRENT_USER);
  END IF;
EXCEPTION
  -- A superuser already has this ability and may not hold ADMIN on the role; failing the
  -- migration there would block every environment to fix one. The tests report the gap
  -- loudly enough on their own.
  WHEN insufficient_privilege THEN
    RAISE NOTICE 'Could not grant SET on authenticated/anon to %; RLS tests may fail.',
      CURRENT_USER;
END $$;
