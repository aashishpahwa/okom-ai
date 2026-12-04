/*
  # Agent access: the credentials behind the MCP server

  Okom exposes its operations to Claude, Codex and any other MCP client at /mcp. Two kinds
  of credential get a request through that door, and both live here:

    personal_access_tokens  a token a person mints in Settings and pastes into a CLI or a
                            config file. Shown once, stored as a hash.
    oauth_*                 what an MCP client obtains by sending the person through the
                            consent screen. Okom is the OAuth 2.1 authorization server for
                            its own MCP resource, because the identity provider (Neon Auth)
                            is managed and cannot be taught to issue tokens for us.

  Everything is keyed to app_users, not to a workspace: a person connects Claude once and
  then names a workspace per call, exactly as the REST API does. A grant or a token MAY be
  pinned to one workspace, in which case the tenancy gate refuses every other id.

  Tokens and codes are stored as sha256 hashes, so a database dump yields nothing a
  client could present. The display prefix on a PAT exists so the Settings list can say
  "okom_pat_a1b2..." without holding the token. A confidential client's secret is the one
  value kept recoverable (Fernet, like mailbox credentials) because the token endpoint has
  to compare it on every exchange; MCP clients are public clients and rarely have one.

  agent_actions is the audit trail. Every tool call an agent makes is one row: who, with
  which credential, did what, in which workspace, and what it cost. The product promise is
  that every agent shows its work, and that has to hold for a customer's own Claude too.
*/

-- ─── Personal access tokens ────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS personal_access_tokens (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id       uuid NOT NULL REFERENCES app_users (id) ON DELETE CASCADE,
  name          text NOT NULL,
  token_hash    text NOT NULL UNIQUE,
  -- The first characters of the token, for recognition in a list. Not a secret.
  prefix        text NOT NULL,
  scopes        text[] NOT NULL DEFAULT '{}',
  -- Null means every workspace the user belongs to, checked per call.
  workspace_id  uuid REFERENCES workspaces (id) ON DELETE CASCADE,
  expires_at    timestamptz,
  revoked_at    timestamptz,
  last_used_at  timestamptz,
  created_at    timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_personal_access_tokens_user
  ON personal_access_tokens (user_id, created_at DESC);

-- ─── OAuth clients (RFC 7591 registrations and Client ID Metadata Documents) ──

CREATE TABLE IF NOT EXISTS oauth_clients (
  -- A UUID for a dynamically registered client, or the https URL of a metadata document.
  client_id                  text PRIMARY KEY,
  client_secret_encrypted    text NOT NULL DEFAULT '',
  client_name                text NOT NULL DEFAULT '',
  client_uri                 text NOT NULL DEFAULT '',
  redirect_uris              text[] NOT NULL DEFAULT '{}',
  grant_types                text[] NOT NULL DEFAULT '{authorization_code,refresh_token}',
  response_types             text[] NOT NULL DEFAULT '{code}',
  token_endpoint_auth_method text NOT NULL DEFAULT 'none',
  scope                      text NOT NULL DEFAULT '',
  source                     text NOT NULL DEFAULT 'dcr' CHECK (source IN ('dcr', 'cimd')),
  -- The registration request as received, for anything the columns above do not carry.
  metadata                   jsonb NOT NULL DEFAULT '{}'::jsonb,
  created_at                 timestamptz NOT NULL DEFAULT now(),
  last_used_at               timestamptz
);

-- ─── Grants: one row per person × client consent ──────────────────────────

CREATE TABLE IF NOT EXISTS oauth_grants (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id       uuid NOT NULL REFERENCES app_users (id) ON DELETE CASCADE,
  client_id     text NOT NULL REFERENCES oauth_clients (client_id) ON DELETE CASCADE,
  scopes        text[] NOT NULL DEFAULT '{}',
  workspace_id  uuid REFERENCES workspaces (id) ON DELETE CASCADE,
  created_at    timestamptz NOT NULL DEFAULT now(),
  revoked_at    timestamptz,
  last_used_at  timestamptz
);

CREATE INDEX IF NOT EXISTS idx_oauth_grants_user
  ON oauth_grants (user_id, created_at DESC);

-- ─── Authorization codes: single use, a minute to live ─────────────────────

CREATE TABLE IF NOT EXISTS oauth_authorization_codes (
  code_hash                      text PRIMARY KEY,
  grant_id                       uuid NOT NULL REFERENCES oauth_grants (id) ON DELETE CASCADE,
  code_challenge                 text NOT NULL,
  redirect_uri                   text NOT NULL,
  redirect_uri_provided_explicitly boolean NOT NULL DEFAULT true,
  resource                       text,
  expires_at                     timestamptz NOT NULL,
  used_at                        timestamptz
);

-- ─── Access and refresh tokens ────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS oauth_tokens (
  token_hash    text PRIMARY KEY,
  grant_id      uuid NOT NULL REFERENCES oauth_grants (id) ON DELETE CASCADE,
  kind          text NOT NULL CHECK (kind IN ('access', 'refresh')),
  resource      text,
  expires_at    timestamptz NOT NULL,
  revoked_at    timestamptz,
  created_at    timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_oauth_tokens_grant
  ON oauth_tokens (grant_id, kind);

-- ─── Audit trail ──────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS agent_actions (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  -- Null for calls that are not workspace-scoped (whoami, list_workspaces).
  workspace_id  uuid REFERENCES workspaces (id) ON DELETE CASCADE,
  user_id       uuid NOT NULL REFERENCES app_users (id) ON DELETE CASCADE,
  -- 'pat:<id>' or 'grant:<id>', so a row can be traced to the credential that made it.
  credential    text NOT NULL,
  client_name   text NOT NULL DEFAULT '',
  tool          text NOT NULL,
  -- The arguments as received, minus anything that looks like a secret.
  args          jsonb NOT NULL DEFAULT '{}'::jsonb,
  ok            boolean NOT NULL,
  error         text NOT NULL DEFAULT '',
  credits_spent integer NOT NULL DEFAULT 0,
  duration_ms   integer NOT NULL DEFAULT 0,
  created_at    timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_agent_actions_workspace
  ON agent_actions (workspace_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_agent_actions_user
  ON agent_actions (user_id, created_at DESC);

-- All of these are read and written through the API's owner connection only. RLS on with
-- no policies is deny-all for every other role, which is the intent: a token hash is not
-- something the browser role should ever be able to select.
ALTER TABLE personal_access_tokens ENABLE ROW LEVEL SECURITY;
ALTER TABLE oauth_clients ENABLE ROW LEVEL SECURITY;
ALTER TABLE oauth_grants ENABLE ROW LEVEL SECURITY;
ALTER TABLE oauth_authorization_codes ENABLE ROW LEVEL SECURITY;
ALTER TABLE oauth_tokens ENABLE ROW LEVEL SECURITY;
ALTER TABLE agent_actions ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON personal_access_tokens FROM authenticated, anon;
REVOKE ALL ON oauth_clients FROM authenticated, anon;
REVOKE ALL ON oauth_grants FROM authenticated, anon;
REVOKE ALL ON oauth_authorization_codes FROM authenticated, anon;
REVOKE ALL ON oauth_tokens FROM authenticated, anon;
REVOKE ALL ON agent_actions FROM authenticated, anon;
