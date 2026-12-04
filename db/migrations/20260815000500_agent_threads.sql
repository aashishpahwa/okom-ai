/*
  # Agent conversations

  The campaign architect is a chat: the user describes what they want, the agent asks
  questions and proposes a blueprint. Persisting the transcript means a user can come back
  to a half-designed campaign, and gives the agent its own history on resume.

  1. New tables
    - `agent_threads`  — one per campaign design conversation
    - `agent_messages` — the turns, including tool calls, so the UI can replay how a
                         blueprint was arrived at

  2. Security
    - Scoped by is_member(workspace_id).
*/

CREATE TABLE IF NOT EXISTS agent_threads (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  workspace_id  uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
  campaign_id   uuid REFERENCES campaigns(id) ON DELETE CASCADE,
  agent         text NOT NULL DEFAULT 'architect',
  title         text NOT NULL DEFAULT '',
  status        text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'closed')),
  created_by    uuid REFERENCES app_users(id) ON DELETE SET NULL,
  created_at    timestamptz NOT NULL DEFAULT now(),
  updated_at    timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_agent_threads_campaign ON agent_threads (campaign_id);
CREATE INDEX IF NOT EXISTS idx_agent_threads_workspace
  ON agent_threads (workspace_id, updated_at DESC);

DROP TRIGGER IF EXISTS agent_threads_updated_at ON agent_threads;
CREATE TRIGGER agent_threads_updated_at
  BEFORE UPDATE ON agent_threads
  FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE TABLE IF NOT EXISTS agent_messages (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  thread_id     uuid NOT NULL REFERENCES agent_threads(id) ON DELETE CASCADE,
  workspace_id  uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,

  role          text NOT NULL CHECK (role IN ('user', 'assistant', 'tool', 'system')),
  content       text NOT NULL DEFAULT '',
  -- Tool calls and their results, kept so the UI can show "proposed this blueprint"
  -- inline and so a resumed thread replays with full fidelity.
  tool_calls    jsonb NOT NULL DEFAULT '[]',
  -- Set when this turn produced a blueprint, linking chat to canvas.
  blueprint_id  uuid REFERENCES campaign_blueprints(id) ON DELETE SET NULL,

  credits_spent bigint NOT NULL DEFAULT 0,
  created_at    timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_agent_messages_thread ON agent_messages (thread_id, created_at);

ALTER TABLE agent_threads  ENABLE ROW LEVEL SECURITY;
ALTER TABLE agent_messages ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "members manage threads" ON agent_threads;
CREATE POLICY "members manage threads" ON agent_threads FOR ALL TO authenticated
  USING (is_member(workspace_id)) WITH CHECK (is_member(workspace_id));

DROP POLICY IF EXISTS "members read messages" ON agent_messages;
CREATE POLICY "members read messages" ON agent_messages FOR SELECT TO authenticated
  USING (is_member(workspace_id));

-- ─── Grants ──────────────────────────────────────────────────────────────────

GRANT SELECT, INSERT, UPDATE, DELETE ON agent_threads TO authenticated;
GRANT SELECT ON agent_messages TO authenticated;
