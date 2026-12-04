/*
  # Campaigns as data

  The core idea of the product: a campaign is a versioned DAG stored as jsonb, not code.
  The architect agent composes it from the node registry (core/nodes/), the UI renders and
  edits it, and the worker executes it. Supporting a new kind of campaign means adding a
  node kind, never a migration.

  1. New tables
    - `campaigns`           — the container; may override the workspace brand
    - `campaign_blueprints` — versioned graph jsonb. Source of truth for campaign shape.
    - `lead_schemas`        — the columns the agent invented for this campaign
    - `leads`               — shape-flexible rows; a link-building lead is a blog post,
                              an ABM lead is a person. One table, jsonb payload.
    - `lead_events`         — per-lead audit trail
    - `campaign_runs` / `node_runs` — execution state for the run monitor
    - `approvals`           — the human_review gate ("give me the competitors, you select")

  2. Security
    - Everything scoped by is_member(workspace_id).
*/

-- ─── campaigns ───────────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS campaigns (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  workspace_id  uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,

  name          text NOT NULL DEFAULT 'Untitled campaign',
  -- What the user typed. Kept verbatim: it is the agent's brief and the audit trail for
  -- why the blueprint looks the way it does.
  goal_prompt   text NOT NULL DEFAULT '',

  status        text NOT NULL DEFAULT 'draft'
                CHECK (status IN ('draft', 'ready', 'running', 'paused', 'completed', 'failed')),

  -- NULL inherits the workspace default brand. Set to run outreach under a different
  -- identity, which is how an agency serves several clients from one workspace.
  brand_id      uuid REFERENCES workspace_brands(id) ON DELETE SET NULL,

  active_blueprint_id uuid,   -- FK added after campaign_blueprints exists

  -- Hard ceiling. The engine stops the campaign rather than spending past this.
  budget_credits  bigint NOT NULL DEFAULT 0,
  spent_credits   bigint NOT NULL DEFAULT 0,

  created_by    uuid REFERENCES app_users(id) ON DELETE SET NULL,
  created_at    timestamptz NOT NULL DEFAULT now(),
  updated_at    timestamptz NOT NULL DEFAULT now(),
  started_at    timestamptz,
  completed_at  timestamptz
);

CREATE INDEX IF NOT EXISTS idx_campaigns_workspace ON campaigns (workspace_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_campaigns_status ON campaigns (status) WHERE status = 'running';

DROP TRIGGER IF EXISTS campaigns_updated_at ON campaigns;
CREATE TRIGGER campaigns_updated_at
  BEFORE UPDATE ON campaigns
  FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- ─── campaign_blueprints ─────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS campaign_blueprints (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  campaign_id   uuid NOT NULL REFERENCES campaigns(id) ON DELETE CASCADE,
  version       integer NOT NULL,

  /* {
       "nodes": [{ "id", "kind", "config": {...}, "inputs": [...], "position": {x,y} }],
       "notes": "..."
     }
     Validated against the node registry's per-kind JSON Schemas before it is stored.
  */
  graph         jsonb NOT NULL DEFAULT '{"nodes": []}',

  authored_by   text NOT NULL DEFAULT 'agent' CHECK (authored_by IN ('agent', 'user')),
  note          text NOT NULL DEFAULT '',
  -- What the agent projected this would cost, so we can compare against reality later.
  estimated_credits bigint NOT NULL DEFAULT 0,

  created_by    uuid REFERENCES app_users(id) ON DELETE SET NULL,
  created_at    timestamptz NOT NULL DEFAULT now(),
  UNIQUE (campaign_id, version)
);

CREATE INDEX IF NOT EXISTS idx_blueprints_campaign
  ON campaign_blueprints (campaign_id, version DESC);

-- Versioning is what lets the agent revise a campaign without destroying a running one:
-- the run pins the blueprint it started with.
ALTER TABLE campaigns
  DROP CONSTRAINT IF EXISTS campaigns_active_blueprint_fk;
ALTER TABLE campaigns
  ADD CONSTRAINT campaigns_active_blueprint_fk
  FOREIGN KEY (active_blueprint_id) REFERENCES campaign_blueprints(id) ON DELETE SET NULL;

-- ─── lead_schemas ────────────────────────────────────────────────────────────
-- The agent decides what a "lead" means for this campaign. The lead table in the UI is
-- rendered from this, so new campaign types need no frontend work.

CREATE TABLE IF NOT EXISTS lead_schemas (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  campaign_id   uuid NOT NULL UNIQUE REFERENCES campaigns(id) ON DELETE CASCADE,
  /* [{ "key": "dr", "label": "Domain rating", "type": "number",
        "description": "...", "source_node": "competitor_discovery_1" }] */
  fields        jsonb NOT NULL DEFAULT '[]',
  created_at    timestamptz NOT NULL DEFAULT now(),
  updated_at    timestamptz NOT NULL DEFAULT now()
);

DROP TRIGGER IF EXISTS lead_schemas_updated_at ON lead_schemas;
CREATE TRIGGER lead_schemas_updated_at
  BEFORE UPDATE ON lead_schemas
  FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- ─── leads ───────────────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS leads (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  workspace_id  uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
  campaign_id   uuid NOT NULL REFERENCES campaigns(id) ON DELETE CASCADE,

  -- Natural key for dedupe within a campaign: a domain, a URL, an email. Whatever the
  -- source node decides identity means for this campaign type.
  external_key  text NOT NULL,

  -- Everything the agent gathered, shaped by lead_schemas.fields.
  data          jsonb NOT NULL DEFAULT '{}',

  email         text NOT NULL DEFAULT '',   -- promoted out of data: indexed, suppression-checked
  stage         text NOT NULL DEFAULT 'discovered'
                CHECK (stage IN ('discovered', 'researching', 'awaiting_review', 'approved',
                                 'rejected', 'enrolled', 'contacted', 'replied', 'closed')),
  score         numeric(6,2),

  source_node_id text NOT NULL DEFAULT '',
  created_at    timestamptz NOT NULL DEFAULT now(),
  updated_at    timestamptz NOT NULL DEFAULT now(),

  UNIQUE (campaign_id, external_key)
);

CREATE INDEX IF NOT EXISTS idx_leads_campaign_stage ON leads (campaign_id, stage);
CREATE INDEX IF NOT EXISTS idx_leads_workspace ON leads (workspace_id);
CREATE INDEX IF NOT EXISTS idx_leads_email ON leads (lower(email)) WHERE email <> '';
-- Lets filter_rules and llm_qualify query agent-invented fields without a migration.
CREATE INDEX IF NOT EXISTS idx_leads_data ON leads USING gin (data jsonb_path_ops);

DROP TRIGGER IF EXISTS leads_updated_at ON leads;
CREATE TRIGGER leads_updated_at
  BEFORE UPDATE ON leads
  FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE TABLE IF NOT EXISTS lead_events (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  workspace_id  uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
  lead_id       uuid NOT NULL REFERENCES leads(id) ON DELETE CASCADE,
  event_type    text NOT NULL,
  node_id       text NOT NULL DEFAULT '',
  payload       jsonb NOT NULL DEFAULT '{}',
  created_at    timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_lead_events_lead ON lead_events (lead_id, created_at DESC);

-- ─── execution state ─────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS campaign_runs (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  workspace_id  uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
  campaign_id   uuid NOT NULL REFERENCES campaigns(id) ON DELETE CASCADE,
  -- Pinned so an agent revision mid-run cannot change the graph underneath the worker.
  blueprint_id  uuid NOT NULL REFERENCES campaign_blueprints(id) ON DELETE RESTRICT,
  status        text NOT NULL DEFAULT 'running'
                CHECK (status IN ('running', 'paused', 'completed', 'failed', 'cancelled')),
  stats         jsonb NOT NULL DEFAULT '{}',
  error         text NOT NULL DEFAULT '',
  started_at    timestamptz NOT NULL DEFAULT now(),
  finished_at   timestamptz
);

CREATE INDEX IF NOT EXISTS idx_campaign_runs_campaign
  ON campaign_runs (campaign_id, started_at DESC);

CREATE TABLE IF NOT EXISTS node_runs (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  workspace_id  uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
  run_id        uuid NOT NULL REFERENCES campaign_runs(id) ON DELETE CASCADE,
  campaign_id   uuid NOT NULL REFERENCES campaigns(id) ON DELETE CASCADE,

  node_id       text NOT NULL,      -- matches a node id inside the blueprint graph
  kind          text NOT NULL,
  status        text NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'running', 'waiting', 'completed', 'failed', 'skipped')),

  leads_in      integer NOT NULL DEFAULT 0,
  leads_out     integer NOT NULL DEFAULT 0,
  credits_spent bigint NOT NULL DEFAULT 0,
  stats         jsonb NOT NULL DEFAULT '{}',
  error         text NOT NULL DEFAULT '',

  started_at    timestamptz,
  finished_at   timestamptz,
  created_at    timestamptz NOT NULL DEFAULT now(),
  UNIQUE (run_id, node_id)
);

CREATE INDEX IF NOT EXISTS idx_node_runs_run ON node_runs (run_id);

-- ─── approvals ───────────────────────────────────────────────────────────────
-- The human_review node writes one of these and halts its branch. This is the
-- "I will give you the competitors, you select the ones you want" step.

CREATE TABLE IF NOT EXISTS approvals (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  workspace_id  uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
  campaign_id   uuid NOT NULL REFERENCES campaigns(id) ON DELETE CASCADE,
  run_id        uuid REFERENCES campaign_runs(id) ON DELETE CASCADE,
  node_id       text NOT NULL,

  kind          text NOT NULL DEFAULT 'lead_selection'
                CHECK (kind IN ('lead_selection', 'blueprint_change', 'send_approval')),
  title         text NOT NULL DEFAULT '',
  instructions  text NOT NULL DEFAULT '',
  payload       jsonb NOT NULL DEFAULT '{}',

  status        text NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'approved', 'rejected', 'expired')),
  -- Which lead ids the human kept.
  selection     jsonb NOT NULL DEFAULT '[]',

  resolved_by   uuid REFERENCES app_users(id) ON DELETE SET NULL,
  resolved_at   timestamptz,
  created_at    timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_approvals_pending
  ON approvals (workspace_id, created_at DESC) WHERE status = 'pending';

-- ─── RLS ─────────────────────────────────────────────────────────────────────

ALTER TABLE campaigns           ENABLE ROW LEVEL SECURITY;
ALTER TABLE campaign_blueprints ENABLE ROW LEVEL SECURITY;
ALTER TABLE lead_schemas        ENABLE ROW LEVEL SECURITY;
ALTER TABLE leads               ENABLE ROW LEVEL SECURITY;
ALTER TABLE lead_events         ENABLE ROW LEVEL SECURITY;
ALTER TABLE campaign_runs       ENABLE ROW LEVEL SECURITY;
ALTER TABLE node_runs           ENABLE ROW LEVEL SECURITY;
ALTER TABLE approvals           ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "members manage campaigns" ON campaigns;
CREATE POLICY "members manage campaigns" ON campaigns FOR ALL TO authenticated
  USING (is_member(workspace_id)) WITH CHECK (is_member(workspace_id));

DROP POLICY IF EXISTS "members manage leads" ON leads;
CREATE POLICY "members manage leads" ON leads FOR ALL TO authenticated
  USING (is_member(workspace_id)) WITH CHECK (is_member(workspace_id));

DROP POLICY IF EXISTS "members resolve approvals" ON approvals;
CREATE POLICY "members resolve approvals" ON approvals FOR ALL TO authenticated
  USING (is_member(workspace_id)) WITH CHECK (is_member(workspace_id));

DROP POLICY IF EXISTS "members read lead events" ON lead_events;
CREATE POLICY "members read lead events" ON lead_events FOR SELECT TO authenticated
  USING (is_member(workspace_id));

DROP POLICY IF EXISTS "members read runs" ON campaign_runs;
CREATE POLICY "members read runs" ON campaign_runs FOR SELECT TO authenticated
  USING (is_member(workspace_id));

DROP POLICY IF EXISTS "members read node runs" ON node_runs;
CREATE POLICY "members read node runs" ON node_runs FOR SELECT TO authenticated
  USING (is_member(workspace_id));

-- Blueprints and lead schemas hang off campaigns, so membership is checked through them.
DROP POLICY IF EXISTS "members manage blueprints" ON campaign_blueprints;
CREATE POLICY "members manage blueprints" ON campaign_blueprints FOR ALL TO authenticated
  USING (EXISTS (SELECT 1 FROM campaigns c
                 WHERE c.id = campaign_blueprints.campaign_id AND is_member(c.workspace_id)))
  WITH CHECK (EXISTS (SELECT 1 FROM campaigns c
                 WHERE c.id = campaign_blueprints.campaign_id AND is_member(c.workspace_id)));

DROP POLICY IF EXISTS "members manage lead schemas" ON lead_schemas;
CREATE POLICY "members manage lead schemas" ON lead_schemas FOR ALL TO authenticated
  USING (EXISTS (SELECT 1 FROM campaigns c
                 WHERE c.id = lead_schemas.campaign_id AND is_member(c.workspace_id)))
  WITH CHECK (EXISTS (SELECT 1 FROM campaigns c
                 WHERE c.id = lead_schemas.campaign_id AND is_member(c.workspace_id)));

-- ─── Grants ──────────────────────────────────────────────────────────────────

GRANT SELECT, INSERT, UPDATE, DELETE ON campaigns TO authenticated;
GRANT SELECT, INSERT, UPDATE, DELETE ON campaign_blueprints TO authenticated;
GRANT SELECT, INSERT, UPDATE, DELETE ON lead_schemas TO authenticated;
GRANT SELECT, INSERT, UPDATE, DELETE ON leads TO authenticated;
GRANT SELECT, INSERT, UPDATE, DELETE ON approvals TO authenticated;
GRANT SELECT ON lead_events TO authenticated;
GRANT SELECT ON campaign_runs TO authenticated;
GRANT SELECT ON node_runs TO authenticated;
