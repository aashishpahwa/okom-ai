/*
  # Indexes for the dashboard, the reply inbox and the lead timeline

  The screens added alongside this migration read `messages` along two access paths the
  table had no index for. Both worked fine on a demo workspace and both are sequential
  scans of the whole table, which is the sort of thing that is invisible until a customer
  succeeds and then is the first thing to fall over.

  1. `messages (workspace_id, direction, created_at DESC)`
     The inbox lists inbound mail for one workspace, newest first, and the dashboard
     aggregates outbound counts for one workspace. `messages` previously had no index
     mentioning `workspace_id` at all — only `campaign_id` — so every workspace-scoped read
     scanned every tenant's mail.

  2. `messages (lead_id)`
     The lead drawer's timeline pulls every message for one lead. Same problem, narrower.

  3. `leads (campaign_id, created_at)`
     The lead table's default ordering. `idx_leads_campaign_stage` serves the stage filter
     but cannot supply this sort, so a campaign with thousands of leads sorted every page.

  Created CONCURRENTLY is deliberately *not* used: it cannot run inside the transaction the
  migration runner wraps each file in, and these tables are small enough at this stage that
  a brief lock costs less than the complexity of an out-of-band index build.
*/

CREATE INDEX IF NOT EXISTS idx_messages_workspace_direction
  ON messages (workspace_id, direction, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_messages_lead
  ON messages (lead_id, created_at DESC)
  WHERE lead_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_leads_campaign_created
  ON leads (campaign_id, created_at);

/*
  Sending outcomes are counted with FILTER clauses over `sent_at` and `replied_at`, always
  scoped to one campaign. A partial index on the replied rows keeps the reply-rate
  aggregate off the full message set: replies are a single-digit percentage of sends, so
  the index stays a fraction of the table's size.
*/
CREATE INDEX IF NOT EXISTS idx_messages_campaign_replied
  ON messages (campaign_id)
  WHERE replied_at IS NOT NULL;
