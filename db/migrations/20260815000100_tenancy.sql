/*
  # Tenancy foundation

  Replaces the single-owner model of the original back-office with workspaces.

  1. New tables
    - `workspaces`         — the tenant. Owns everything else in the system.
    - `workspace_members`  — user ↔ workspace with a role (owner/admin/member)
    - `workspace_brands`   — who the customer is, researched from their website at
                             onboarding and injected into email generation (see §2b of the
                             plan). Generalises the hardcoded ODYS_CONTEXT constant.

  2. Helpers
    - `is_member(uuid)`    — SECURITY DEFINER membership check. Must bypass RLS, otherwise
                             the policy on workspace_members would recurse into itself.
    - `has_role(uuid, text[])` — same, for privileged operations
    (`set_updated_at()` and `app.current_user_id()` come from the identity migration.)

  3. Security
    - RLS on all three tables, scoped by membership. There is no `USING (true)` policy
      anywhere in this schema; that is the bug the old app had.
*/

-- ─── workspaces ──────────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS workspaces (
  id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  name            text NOT NULL,
  slug            text UNIQUE NOT NULL,
  plan            text NOT NULL DEFAULT 'free' CHECK (plan IN ('free', 'starter', 'pro', 'agency')),
  -- Denormalised running total of credit_ledger. Maintained by trigger in the billing
  -- migration so a balance check is one indexed read rather than a sum over the ledger.
  credit_balance  bigint NOT NULL DEFAULT 0,
  -- Campaigns never send outside this window, in the workspace's own timezone.
  timezone        text NOT NULL DEFAULT 'UTC',
  send_window_start smallint NOT NULL DEFAULT 9  CHECK (send_window_start BETWEEN 0 AND 23),
  send_window_end   smallint NOT NULL DEFAULT 17 CHECK (send_window_end   BETWEEN 0 AND 23),
  send_on_weekends  boolean NOT NULL DEFAULT false,
  created_at      timestamptz NOT NULL DEFAULT now(),
  updated_at      timestamptz NOT NULL DEFAULT now()
);

DROP TRIGGER IF EXISTS workspaces_updated_at ON workspaces;
CREATE TRIGGER workspaces_updated_at
  BEFORE UPDATE ON workspaces
  FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- ─── workspace_members ───────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS workspace_members (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  workspace_id  uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
  user_id       uuid NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
  role          text NOT NULL DEFAULT 'member' CHECK (role IN ('owner', 'admin', 'member')),
  created_at    timestamptz NOT NULL DEFAULT now(),
  UNIQUE (workspace_id, user_id)
);

CREATE INDEX IF NOT EXISTS idx_workspace_members_user ON workspace_members(user_id);
CREATE INDEX IF NOT EXISTS idx_workspace_members_workspace ON workspace_members(workspace_id);

-- ─── Membership helpers ──────────────────────────────────────────────────────
-- SECURITY DEFINER is load-bearing: these run inside RLS policies on the very table they
-- query, so they must not themselves be subject to RLS. search_path is pinned so a caller
-- cannot shadow workspace_members with a temp table and grant themselves access.

CREATE OR REPLACE FUNCTION is_member(ws_id uuid)
RETURNS boolean
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
  SELECT EXISTS (
    SELECT 1 FROM workspace_members
    WHERE workspace_id = ws_id AND user_id = app.current_user_id()
  );
$$;

CREATE OR REPLACE FUNCTION has_role(ws_id uuid, roles text[])
RETURNS boolean
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
  SELECT EXISTS (
    SELECT 1 FROM workspace_members
    WHERE workspace_id = ws_id AND user_id = app.current_user_id() AND role = ANY(roles)
  );
$$;

ALTER TABLE workspaces ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "members read their workspaces" ON workspaces;
CREATE POLICY "members read their workspaces"
  ON workspaces FOR SELECT TO authenticated
  USING (is_member(id));

DROP POLICY IF EXISTS "owners and admins update their workspace" ON workspaces;
CREATE POLICY "owners and admins update their workspace"
  ON workspaces FOR UPDATE TO authenticated
  USING (has_role(id, ARRAY['owner', 'admin']))
  WITH CHECK (has_role(id, ARRAY['owner', 'admin']));

DROP POLICY IF EXISTS "owners delete their workspace" ON workspaces;
CREATE POLICY "owners delete their workspace"
  ON workspaces FOR DELETE TO authenticated
  USING (has_role(id, ARRAY['owner']));

-- Workspace creation goes through the API (it must also seed membership and the signup
-- credit grant in one transaction), so there is deliberately no INSERT policy here.

ALTER TABLE workspace_members ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "members read the roster" ON workspace_members;
CREATE POLICY "members read the roster"
  ON workspace_members FOR SELECT TO authenticated
  USING (is_member(workspace_id));

DROP POLICY IF EXISTS "owners and admins add members" ON workspace_members;
CREATE POLICY "owners and admins add members"
  ON workspace_members FOR INSERT TO authenticated
  WITH CHECK (has_role(workspace_id, ARRAY['owner', 'admin']));

DROP POLICY IF EXISTS "owners and admins change roles" ON workspace_members;
CREATE POLICY "owners and admins change roles"
  ON workspace_members FOR UPDATE TO authenticated
  USING (has_role(workspace_id, ARRAY['owner', 'admin']))
  WITH CHECK (has_role(workspace_id, ARRAY['owner', 'admin']));

DROP POLICY IF EXISTS "owners and admins remove members" ON workspace_members;
CREATE POLICY "owners and admins remove members"
  ON workspace_members FOR DELETE TO authenticated
  USING (has_role(workspace_id, ARRAY['owner', 'admin']));

-- Deferred here from the identity migration: it reads workspace_members, which only
-- exists from this migration onward. Members of a shared workspace need to see each
-- other's name and email in the roster.
DROP POLICY IF EXISTS "users read co-members" ON app_users;
CREATE POLICY "users read co-members"
  ON app_users FOR SELECT TO authenticated
  USING (EXISTS (
    SELECT 1
    FROM workspace_members mine
    JOIN workspace_members theirs ON theirs.workspace_id = mine.workspace_id
    WHERE mine.user_id = app.current_user_id()
      AND theirs.user_id = app_users.id
  ));

-- ─── workspace_brands ────────────────────────────────────────────────────────
-- The generalised ODYS_CONTEXT. One row per brand; a workspace has a default brand, and
-- agencies can hold several (campaigns.brand_id overrides the default per campaign).

CREATE TABLE IF NOT EXISTS workspace_brands (
  id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  workspace_id   uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
  is_default     boolean NOT NULL DEFAULT false,

  website_url    text NOT NULL DEFAULT '',
  company_name   text NOT NULL DEFAULT '',
  summary        text NOT NULL DEFAULT '',   -- the paragraph injected into email prompts
  what_we_sell   text NOT NULL DEFAULT '',
  icp            text NOT NULL DEFAULT '',   -- who they sell to
  tone_notes     text NOT NULL DEFAULT '',
  -- Concrete, citable facts: customer counts, funding, named logos, credentials.
  -- Specificity is what separates a good cold email from a generic one.
  proof_points   jsonb NOT NULL DEFAULT '[]',

  -- 'auto' until a human edits it. Surfaced in the UI to nudge review, because an
  -- unreviewed wrong brand blob silently degrades every email the workspace ever sends.
  source         text NOT NULL DEFAULT 'auto' CHECK (source IN ('auto', 'edited')),
  research_status text NOT NULL DEFAULT 'pending'
    CHECK (research_status IN ('pending', 'running', 'ready', 'failed', 'skipped')),
  research_error text NOT NULL DEFAULT '',
  researched_at  timestamptz,

  -- The off switch. False means emails are written from campaign prompt and lead research
  -- only, which is the right default for anyone doing outreach on a client's behalf.
  use_in_emails  boolean NOT NULL DEFAULT true,

  created_at     timestamptz NOT NULL DEFAULT now(),
  updated_at     timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_workspace_brands_workspace ON workspace_brands(workspace_id);

-- At most one default brand per workspace.
CREATE UNIQUE INDEX IF NOT EXISTS idx_workspace_brands_one_default
  ON workspace_brands(workspace_id) WHERE is_default;

DROP TRIGGER IF EXISTS workspace_brands_updated_at ON workspace_brands;
CREATE TRIGGER workspace_brands_updated_at
  BEFORE UPDATE ON workspace_brands
  FOR EACH ROW EXECUTE FUNCTION set_updated_at();

ALTER TABLE workspace_brands ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "members read brands" ON workspace_brands;
CREATE POLICY "members read brands"
  ON workspace_brands FOR SELECT TO authenticated
  USING (is_member(workspace_id));

DROP POLICY IF EXISTS "members insert brands" ON workspace_brands;
CREATE POLICY "members insert brands"
  ON workspace_brands FOR INSERT TO authenticated
  WITH CHECK (is_member(workspace_id));

DROP POLICY IF EXISTS "members update brands" ON workspace_brands;
CREATE POLICY "members update brands"
  ON workspace_brands FOR UPDATE TO authenticated
  USING (is_member(workspace_id))
  WITH CHECK (is_member(workspace_id));

DROP POLICY IF EXISTS "admins delete brands" ON workspace_brands;
CREATE POLICY "admins delete brands"
  ON workspace_brands FOR DELETE TO authenticated
  USING (has_role(workspace_id, ARRAY['owner', 'admin']));

-- ─── Grants ──────────────────────────────────────────────────────────────────

GRANT SELECT, UPDATE ON workspaces TO authenticated;
GRANT SELECT, INSERT, UPDATE, DELETE ON workspace_members TO authenticated;
GRANT SELECT, INSERT, UPDATE, DELETE ON workspace_brands TO authenticated;
