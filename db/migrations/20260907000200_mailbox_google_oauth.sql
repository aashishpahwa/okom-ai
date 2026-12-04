/*
  # Google OAuth on a mailbox, using the customer's own client credentials

  Reading a Gmail inbox needs the restricted `https://mail.google.com/` scope, which
  obliges the *app owner* to hold a verified Google app and pass an annual CASA security
  assessment. Okom holds neither yet, so the customer registers an OAuth client inside
  their own Google Cloud project and pastes its id and secret here. They are then both the
  developer and the user of that client, and a Workspace-internal app needs no
  verification, has no hundred-user cap and no seven-day refresh-token expiry.

  Nothing here is throwaway. When Okom does hold a verified client, the same columns take
  a platform-wide id and secret instead of a per-customer one, and these two fields simply
  stop being asked for on the form.

  `oauth_refresh_token_encrypted` already existed from the sending migration.

  - `oauth_client_id`               — the customer's OAuth client, not a secret.
  - `oauth_client_secret_encrypted` — Fernet, via core/security.py. Never leaves the repo
                                       layer in readable form (see sequences._clean).
  - `oauth_access_token_encrypted`  — cached so a send does not pay a refresh round trip.
  - `oauth_expires_at`              — when that cached token stops being usable.
*/

ALTER TABLE mailboxes ADD COLUMN IF NOT EXISTS oauth_client_id text NOT NULL DEFAULT '';
ALTER TABLE mailboxes ADD COLUMN IF NOT EXISTS oauth_client_secret_encrypted text NOT NULL DEFAULT '';
ALTER TABLE mailboxes ADD COLUMN IF NOT EXISTS oauth_access_token_encrypted text NOT NULL DEFAULT '';
ALTER TABLE mailboxes ADD COLUMN IF NOT EXISTS oauth_expires_at timestamptz;
