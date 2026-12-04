/*
  # Closed beta

  Okom is invite-only for now. Anyone can ask for access from the public homepage; an
  operator turns a request into an invite code; a signed-in user redeems the code once and
  is allowed to create a workspace.

  One table carries the whole lifecycle, because a request and its invite are the same
  record at different points in time:

    pending  -> the form was submitted, nobody has looked at it
    invited  -> an operator approved it and an invite_code was minted
    redeemed -> a signed-in user entered the code; redeemed_by_user_id says who
    declined -> not this cohort

  The gate itself is enforced in the API (POST /workspaces), not here: existing members
  of a workspace always keep access, and a teammate added through workspace_members never
  needs a code. This table only answers "may this user create a workspace of their own".

  Sign-up is not gated. Better Auth owns sign-up and runs as a separate service; blocking
  it would mean a second copy of the invite list living outside our schema. Letting the
  account exist and gating the workspace is the same outcome with one source of truth.
*/

CREATE TABLE IF NOT EXISTS beta_access_requests (
  id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  email               text NOT NULL,
  name                text NOT NULL DEFAULT '',
  company             text NOT NULL DEFAULT '',
  website             text NOT NULL DEFAULT '',
  -- What they sell and to whom, in their words. Read by a person, never by a model.
  use_case            text NOT NULL DEFAULT '',
  -- A bucket, not a number: "under 500", "500 to 2000", "2000 to 10000", "over 10000".
  monthly_volume      text NOT NULL DEFAULT '',
  status              text NOT NULL DEFAULT 'pending'
                      CHECK (status IN ('pending', 'invited', 'redeemed', 'declined')),
  invite_code         text UNIQUE,
  invited_at          timestamptz,
  redeemed_by_user_id uuid REFERENCES app_users (id) ON DELETE SET NULL,
  redeemed_at         timestamptz,
  created_at          timestamptz NOT NULL DEFAULT now(),
  updated_at          timestamptz NOT NULL DEFAULT now()
);

-- One request per address. A resubmission updates the details and keeps the status, so
-- someone who was already invited cannot knock themselves back to pending by re-applying.
CREATE UNIQUE INDEX IF NOT EXISTS idx_beta_access_requests_email
  ON beta_access_requests (lower(email));

-- The operator's working view: what is waiting, oldest first.
CREATE INDEX IF NOT EXISTS idx_beta_access_requests_pending
  ON beta_access_requests (created_at)
  WHERE status = 'pending';

-- Access checks look a user up by who redeemed, and a user redeems at most one code.
CREATE UNIQUE INDEX IF NOT EXISTS idx_beta_access_requests_redeemed_by
  ON beta_access_requests (redeemed_by_user_id)
  WHERE redeemed_by_user_id IS NOT NULL;

DROP TRIGGER IF EXISTS beta_access_requests_updated_at ON beta_access_requests;
CREATE TRIGGER beta_access_requests_updated_at
  BEFORE UPDATE ON beta_access_requests
  FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- Operator-only data: the public form writes through the API's owner connection, and no
-- end-user role gets to read the list of who else asked. RLS on with no policies means
-- deny-all for anything that is not the owner.
ALTER TABLE beta_access_requests ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON beta_access_requests FROM authenticated, anon;
