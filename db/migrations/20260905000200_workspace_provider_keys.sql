-- Append-only credential versions; no existing configuration or data is removed.
CREATE TABLE IF NOT EXISTS workspace_provider_keys (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    workspace_id uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    provider text NOT NULL,
    credentials_encrypted text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS workspace_provider_keys_lookup
    ON workspace_provider_keys (workspace_id, provider, id DESC);
ALTER TABLE workspace_provider_keys ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON workspace_provider_keys FROM PUBLIC, authenticated, anon;
