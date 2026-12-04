/*
  # Identity foundation

  We run on Neon (plain PostgreSQL) with Better Auth handling signup, sessions and social
  login. Better Auth owns its own tables (`user`, `session`, `account`, ...) and manages
  them with its own migration tooling.

  This migration deliberately does NOT foreign-key into those tables. Instead we keep our
  own `app_users` mirror, keyed by the auth provider's id:

    - Our schema stops depending on another tool's DDL, its column casing, or when it
      chooses to run its migrations. A Better Auth upgrade cannot break our foreign keys.
    - Swapping the auth provider later becomes a change to one sync function rather than a
      rewrite of every foreign key in the system.
    - We get referential integrity, which a bare `user_id text` column with no FK would not.

  `app_users` is populated on login (see api/auth.py: `sync_user`).

  RLS in this system is defence in depth, not the primary gate: the API and worker connect
  as an owner role and enforce tenancy in the repository layer. The policies still matter,
  because they are what contains the damage if a future feature ever hands a connection to
  a less trusted caller.
*/

-- ─── Roles ───────────────────────────────────────────────────────────────────
-- On Supabase these came with the platform. On Neon we own them, so we create them.
-- `authenticated` is the role a request acts as when it represents a signed-in user.

DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
    CREATE ROLE authenticated NOLOGIN NOINHERIT;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
    CREATE ROLE anon NOLOGIN NOINHERIT;
  END IF;
END $$;

GRANT USAGE ON SCHEMA public TO authenticated, anon;

-- ─── Request context ─────────────────────────────────────────────────────────

CREATE SCHEMA IF NOT EXISTS app;
GRANT USAGE ON SCHEMA app TO authenticated, anon;

/*
  The current user, per request.

  Supabase derived this from the request JWT. Here the API sets it explicitly with
  `SET LOCAL app.user_id = '<uuid>'` after verifying the Better Auth session, and every RLS
  policy reads it through this function.

  SET LOCAL is transaction-scoped, so the value cannot leak from one pooled request to the
  next — which is exactly the failure mode a session-scoped SET would introduce.
*/
CREATE OR REPLACE FUNCTION app.current_user_id()
RETURNS uuid
LANGUAGE sql
STABLE
AS $$
  SELECT nullif(current_setting('app.user_id', true), '')::uuid;
$$;

-- ─── app_users ───────────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS app_users (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  -- Better Auth's own primary key (a text id, not a uuid). Unique so the login sync is a
  -- plain upsert and one auth identity can never map to two app users.
  auth_user_id  text UNIQUE NOT NULL,
  email         text NOT NULL,
  name          text NOT NULL DEFAULT '',
  image_url     text NOT NULL DEFAULT '',
  created_at    timestamptz NOT NULL DEFAULT now(),
  updated_at    timestamptz NOT NULL DEFAULT now()
);

-- Case-insensitive: nobody should be able to register Sam@ alongside sam@.
CREATE UNIQUE INDEX IF NOT EXISTS idx_app_users_email ON app_users (lower(email));

CREATE OR REPLACE FUNCTION set_updated_at()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
  NEW.updated_at = now();
  RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS app_users_updated_at ON app_users;
CREATE TRIGGER app_users_updated_at
  BEFORE UPDATE ON app_users
  FOR EACH ROW EXECUTE FUNCTION set_updated_at();

ALTER TABLE app_users ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "users read themselves" ON app_users;
CREATE POLICY "users read themselves"
  ON app_users FOR SELECT TO authenticated
  USING (id = app.current_user_id());

-- (The co-members read policy is added by the tenancy migration,
--  once workspace_members exists.)

DROP POLICY IF EXISTS "users update themselves" ON app_users;
CREATE POLICY "users update themselves"
  ON app_users FOR UPDATE TO authenticated
  USING (id = app.current_user_id())
  WITH CHECK (id = app.current_user_id());

/*
  Upsert an identity from the auth provider. Called on every login.

  Matches on auth_user_id first, then falls back to email so that a user who signs in with
  Google after having signed up with a password lands on the same app_user rather than
  silently getting a second account and losing access to their workspaces.
*/
CREATE OR REPLACE FUNCTION sync_auth_user(
  p_auth_user_id text,
  p_email        text,
  p_name         text DEFAULT '',
  p_image_url    text DEFAULT ''
)
RETURNS uuid
LANGUAGE plpgsql
AS $$
DECLARE
  found_id uuid;
BEGIN
  SELECT id INTO found_id FROM app_users WHERE auth_user_id = p_auth_user_id;

  IF found_id IS NULL THEN
    SELECT id INTO found_id FROM app_users WHERE lower(email) = lower(p_email);
  END IF;

  IF found_id IS NULL THEN
    INSERT INTO app_users (auth_user_id, email, name, image_url)
    VALUES (p_auth_user_id, p_email, coalesce(p_name, ''), coalesce(p_image_url, ''))
    RETURNING id INTO found_id;
  ELSE
    UPDATE app_users
    SET auth_user_id = p_auth_user_id,
        email        = p_email,
        name         = CASE WHEN coalesce(p_name, '') <> '' THEN p_name ELSE name END,
        image_url    = CASE WHEN coalesce(p_image_url, '') <> '' THEN p_image_url ELSE image_url END
    WHERE id = found_id;
  END IF;

  RETURN found_id;
END;
$$;

-- ─── Grants ──────────────────────────────────────────────────────────────────
-- A grant makes a table addressable; RLS decides which rows are visible. Both are
-- required. Supabase applied these platform-wide; on Neon we state them per migration,
-- which is more explicit and means a new table is deny-by-default until we say otherwise.

GRANT SELECT, UPDATE ON app_users TO authenticated;
