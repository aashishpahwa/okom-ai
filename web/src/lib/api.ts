/**
 * Typed client for the FastAPI backend.
 *
 * Every call sends credentials so Better Auth's session cookie travels with it. Errors
 * come back in the shape the API's domain-error handler produces, so `ApiError` carries
 * the machine-readable name as well as the message.
 */
import { clearSessionToken, getSessionToken } from './auth';
import { createEventParser } from './sse';

const BASE = import.meta.env.VITE_API_URL || 'http://localhost:8000';

/**
 * The API's public origin, which the browser knows and the API does not: uvicorn runs
 * without --proxy-headers behind Traefik, so the server cannot derive its own URL. The
 * Google OAuth flow needs it twice, once to show the customer the exact redirect URI to
 * register in their Cloud project, and once to send it with the authorisation request.
 */
export const apiBase = () => BASE.replace(/\/$/, '');

export class ApiError extends Error {
  constructor(
    public status: number,
    public error: string,
    message: string,
    public context: Record<string, unknown> = {},
  ) {
    super(message);
    this.name = 'ApiError';
  }

  /** True when the workspace ran out of credits. The UI offers a top-up rather than a retry. */
  get isOutOfCredits() {
    return this.status === 402;
  }
}

async function send(path: string, init: RequestInit, auth: boolean): Promise<Response> {
  // A public endpoint (the homepage's access form) must not depend on the auth service:
  // a visitor has no session, and a request to that other origin is the one a strict
  // browser is most likely to block. Skip the token and post directly.
  const token = auth ? await getSessionToken() : '';
  const headers: Record<string, string> = {
    'Content-Type': 'application/json',
    ...((init.headers as Record<string, string>) || {}),
  };
  if (token) headers.Authorization = `Bearer ${token}`;

  return fetch(`${BASE}${path}`, {
    ...init,
    headers,
    credentials: 'include',
  });
}

async function request<T>(
  path: string,
  init: RequestInit = {},
  { auth = true }: { auth?: boolean } = {},
): Promise<T> {
  return readJson<T>(await send(path, init, auth));
}

/**
 * A call whose answer streams (`api/sse.py`): each `progress` event goes to `onProgress` as
 * it arrives, and the `result` event is what the promise resolves to.
 */
async function streamRequest<T, P>(
  path: string,
  init: RequestInit,
  onProgress: (event: P) => void,
): Promise<T> {
  const response = await send(
    path,
    { ...init, headers: { ...((init.headers as Record<string, string>) || {}), Accept: 'text/event-stream' } },
    true,
  );
  // A refusal before the work starts (no credits, no such campaign) is a plain JSON error,
  // and so is the whole answer from an API deployed before the stream existed.
  const streaming = (response.headers.get('Content-Type') || '').includes('text/event-stream');
  if (!response.ok || !streaming || !response.body) return readJson<T>(response);

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  const parse = createEventParser();
  for (;;) {
    const { done, value } = await reader.read();
    for (const { event, data } of parse(done ? decoder.decode() : decoder.decode(value, { stream: true }))) {
      const payload = JSON.parse(data);
      if (event === 'progress') {
        onProgress(payload as P);
      } else if (event === 'result') {
        void reader.cancel();
        return payload as T;
      } else if (event === 'error') {
        void reader.cancel();
        throw new ApiError(
          payload?.status ?? 500,
          payload?.error ?? 'Error',
          payload?.message ?? 'The request failed.',
          payload ?? {},
        );
      }
    }
    if (done) break;
  }
  // The server keeps working when the connection drops, so the answer is not lost, only
  // not here yet.
  throw new ApiError(
    0,
    'StreamClosed',
    'The connection dropped before the answer arrived. The work carries on without you, so reload in a minute to see it.',
  );
}

async function readJson<T>(response: Response): Promise<T> {
  if (response.status === 204) return undefined as T;

  const body = await response.json().catch(() => ({}));

  if (!response.ok) {
    // A rejected token is usually one that expired mid-session; drop the cache so the next
    // call fetches a fresh one rather than replaying the stale one forever.
    if (response.status === 401) clearSessionToken();
    throw new ApiError(
      response.status,
      body.error || 'Error',
      body.message || `Request failed with ${response.status}`,
      body,
    );
  }
  return body as T;
}

// ─── Types (mirrors api/schemas.py) ─────────────────────────────────────────

export type Workspace = {
  id: string;
  name: string;
  slug: string;
  plan: string;
  credit_balance: number;
  timezone: string;
  send_window_start: number;
  send_window_end: number;
  send_on_weekends: boolean;
  /** Reply labels whose agent drafts go out without a human reading them first. */
  reply_auto_send_labels: ReplyLabel[];
  role?: string;
  created_at: string;
};

export type ReplyLabel =
  | 'interested'
  | 'objection'
  | 'not_now'
  | 'wrong_person'
  | 'out_of_office'
  | 'unsubscribe'
  | 'bounce';

export type ReplyDraft = {
  id: string;
  campaign_id: string;
  campaign_name: string | null;
  title: string;
  instructions: string;
  status: string;
  from_email: string | null;
  reply_subject: string | null;
  reply_label: ReplyLabel | null;
  lead_key: string | null;
  created_at: string;
  payload: {
    message_id: string;
    label: ReplyLabel;
    subject: string;
    body_html: string;
    to_email: string;
    meeting_slots: string[];
    objection_answered: string;
    words: number;
    attempts: number;
    needs_review: string;
    credits: number;
  };
};

export type ThreadMessage = {
  id: string;
  direction: 'inbound' | 'outbound';
  status: string;
  subject: string;
  body_html: string;
  from_email: string;
  to_email: string;
  reply_label: ReplyLabel | null;
  sent_at: string | null;
  scheduled_at: string | null;
  created_at: string;
};

export type Brand = {
  id: string;
  workspace_id: string;
  is_default: boolean;
  website_url: string;
  company_name: string;
  summary: string;
  what_we_sell: string;
  icp: string;
  tone_notes: string;
  proof_points: string[];
  source: 'auto' | 'edited';
  research_status: 'pending' | 'running' | 'ready' | 'failed' | 'skipped';
  research_error: string;
  use_in_emails: boolean;
  researched_at: string | null;
};

export type Member = {
  user_id: string;
  email: string | null;
  name: string | null;
  role: string;
  created_at: string;
};

export type CreditSummary = {
  balance: number;
  /** Credits charged for one delivered contact, the only thing a balance is spent on. */
  result_price: number;
  recent: Array<{
    delta: number;
    balance_after: number;
    reason: string;
    ref_type: string;
    created_at: string;
  }>;
};

export type CurrentUser = {
  id: string;
  email: string;
  name: string;
  /** Operator of the closed beta. Decides whether the console is offered, never whether
   *  it is allowed: every admin route re-checks server side. */
  is_admin: boolean;
  /** Access requests waiting on an operator. Always 0 for everyone else. */
  beta_pending: number;
};


export type NodeKind = {
  kind: string;
  category: 'source' | 'enrich' | 'decide' | 'act';
  title: string;
  description: string;
  config_schema: Record<string, unknown>;
  emits: string[];
  cost_per_lead: number;
  cost_flat: number;
  takes_input: boolean;
  terminal: boolean;
  blocking: boolean;
};

export type BlueprintNode = {
  id: string;
  kind: string;
  config: Record<string, unknown>;
  inputs: string[];
  position?: { x: number; y: number };
};

export type Graph = { nodes: BlueprintNode[]; notes?: string };

export type Blueprint = {
  id: string;
  campaign_id: string;
  version: number;
  graph: Graph;
  authored_by: 'agent' | 'user';
  note: string;
  estimated_credits: number;
  created_at: string;
};

export type Campaign = {
  id: string;
  workspace_id: string;
  name: string;
  goal_prompt: string;
  status: 'draft' | 'ready' | 'running' | 'paused' | 'completed' | 'failed';
  budget_credits: number;
  spent_credits: number;
  lead_count?: number;
  /** People a finished run is holding until someone approves them (the list only). */
  awaiting_send?: number;
  created_at: string;
};

export type NodeRun = {
  node_id: string;
  kind: string;
  status: 'pending' | 'running' | 'waiting' | 'completed' | 'failed' | 'skipped';
  leads_in: number;
  leads_out: number;
  credits_spent: number;
  stats: Record<string, unknown>;
  error: string;
};

export type CampaignDetail = {
  campaign: Campaign;
  blueprint: Blueprint | null;
  run: { id: string; status: string; started_at: string } | null;
  node_runs: NodeRun[];
  lead_schema: LeadField[];
  lead_count: number;
  /** People each sequence step is holding for a yes, by node id. Empty once decided. */
  awaiting_send?: Record<string, number>;
};

export type LeadField = { key: string; label: string; description: string; source_node: string };

export type EmailPreview = {
  lead: Record<string, unknown>;
  step: { number: number; total: number; label: string };
  subject: string;
  body_html: string;
  words: number;
  credits: number;
  sender_name: string;
  has_mailbox: boolean;
};

export type NodeLeads = {
  node_id: string;
  kind: string;
  status: string;
  leads_in: number;
  leads_out: number;
  credits_spent: number;
  stats: Record<string, unknown>;
  error: string | null;
  schema: LeadField[];
  inputs: string[];
  in: Lead[];
  out: Lead[];
  dropped: Lead[];
  /** Only present while the node is running. */
  progress: {
    done: number;
    total: number;
    fields: string[];
    done_leads: Lead[];
    pending: number;
  } | Record<string, never>;
};

export type Lead = {
  id: string;
  external_key: string;
  email: string;
  stage: string;
  score: number | null;
  data: Record<string, unknown>;
  created_at: string;
  /**
   * Present on a lead in a node's dropped bucket: the reason the node recorded when it
   * let the lead go, as a key, in words, and with the step's own detail.
   */
  drop_reason?: string;
  drop_label?: string;
  drop_detail?: string;
};

/** One reason a step dropped leads, how many, and a few of them by name. */
export type DropReason = {
  reason: string;
  label: string;
  count: number;
  examples: Lead[];
};

export type DroppedNode = {
  node_id: string;
  kind: string;
  title: string;
  status: string;
  leads_in: number;
  leads_out: number;
  dropped: number;
  reasons: DropReason[];
};

/** Everything the latest run let go, step by step. */
export type DroppedSummary = {
  run: { id: string; status: string } | null;
  nodes: DroppedNode[];
  total_dropped: number;
};

/** One line of the run log: a provider call the agent made, or a node changing state. */
export type ActivityItem = {
  id: string;
  at: string;
  node_id: string;
  node_title: string;
  kind: 'call' | 'node';
  status: string | null;
  title: string;
  detail: string;
  credits: number;
};

export type RunActivity = {
  run: { id: string; status: string; started_at: string; finished_at: string | null } | null;
  items: ActivityItem[];
  credits: number;
};

export type Approval = {
  id: string;
  node_id: string;
  title: string;
  instructions: string;
  status: string;
  leads: Lead[];
};

export type ChatTurn = {
  role: 'user' | 'assistant';
  content: string;
  created_at: string;
  blueprint_id: string | null;
};

export type ChatReply = {
  reply: string;
  blueprint: Blueprint | null;
  graph: Graph | null;
  estimate: { total_credits: number; per_node: Record<string, number>; assumed_leads: number } | null;
  questions: string[];
  credits_spent: number;
};

/**
 * One step of the architect's work, streamed from POST /chat while it designs. The
 * wording is the server's (`core/agents/architect.py`); `thinking` is the step under way,
 * every other stage is one that finished.
 */
export type DesignStep = {
  stage: 'thinking' | 'looked' | 'drafted' | 'asked';
  message: string;
  /** On `drafted`: the draft's steps in the order the agent listed them. */
  nodes?: { id: string; kind: string; title: string; category: string }[];
  /** On `drafted`: false when the draft failed a check and is being revised. */
  ok?: boolean;
  errors?: string[];
};

export type Mailbox = {
  id: string;
  /** 'smtp' for an app password, 'gmail' when connected through Google OAuth. */
  provider: 'smtp' | 'gmail' | 'outlook';
  email: string;
  display_name: string;
  smtp_host: string;
  daily_cap: number;
  sends_today: number;
  remaining_today?: number;
  status: 'active' | 'paused' | 'error';
  last_error: string;
  /** Null when this mailbox is not warming up. */
  warmup_started_at: string | null;
  /** Sends the ramp adds per day the mailbox actually sends on. */
  warmup_daily_increment: number;
  /** Days this mailbox has already sent on while warming. */
  warmup_days_sent: number;
  /** Which day of the ramp today is, or null when not warming up. */
  warmup_days: number | null;
  /** Empty when replies cannot be read from this mailbox. */
  imap_host: string;
  /** Last successful read of replies, or null before the first. */
  imap_synced_at: string | null;
  imap_last_error: string;
};

// ─── Analytics, inbox and lead detail ───────────────────────────────────────

export type DayPoint = { day: string; sent: number; replied: number };

export type CampaignStats = {
  funnel: { stage: string; count: number }[];
  leads_total: number;
  messages: {
    total: number;
    sent: number;
    pending: number;
    failed: number;
    bounced: number;
    opened: number;
    replied: number;
  };
  enrollments: {
    total: number;
    active: number;
    held: number;
    completed: number;
    replied: number;
    bounced: number;
    unsubscribed: number;
  };
  rates: { open: number; reply: number; bounce: number };
  credits: { spent: number; budget: number };
  started_at: string | null;
  completed_at: string | null;
  series: DayPoint[];
};

export type WorkspaceOverview = {
  campaigns: { total: number; running: number; draft: number; paused: number };
  leads: { total: number; contacted: number; replied: number; awaiting_review: number };
  /** Replies nobody has opened, and replies stopped until a person acts. */
  inbox: { unread: number; waiting: number };
  messages: { sent: number; opened: number; replied: number; sent_7d: number };
  mailboxes: { total: number; active: number; errored: number; remaining_today: number };
  rates: { open: number; reply: number };
  series: DayPoint[];
  pending_approvals: {
    id: string;
    campaign_id: string;
    campaign_name: string;
    kind: 'lead_selection' | 'blueprint_change' | 'send_approval' | 'reply_draft';
    title: string;
    lead_count: number;
    created_at: string;
  }[];
};

/** One entry in a lead's history: an engine event, or an email in either direction. */
export type TimelineItem = {
  kind: 'event' | 'message';
  type: string;
  at: string;
  node_id?: string;
  payload?: Record<string, unknown>;
  id?: string;
  direction?: 'inbound' | 'outbound';
  step_number?: number;
  subject?: string;
  body_html?: string;
  status?: string;
  error?: string;
  from_email?: string;
  to_email?: string;
  sent_at?: string | null;
  opened_at?: string | null;
  replied_at?: string | null;
};

export type LeadDetail = { lead: Lead; schema: LeadField[]; timeline: TimelineItem[] };

export type InboxMessage = {
  id: string;
  campaign_id: string | null;
  campaign_name: string | null;
  lead_id: string | null;
  lead_key: string | null;
  lead_stage: string | null;
  lead_data: Record<string, unknown>;
  subject: string;
  body_html: string;
  from_email: string;
  to_email: string;
  thread_id: string;
  read: boolean;
  created_at: string;
  /** Null until the negotiator has classified it. */
  reply_label: ReplyLabel | null;
  /** '' when the agent handled it; otherwise why a person must: legal, refund, anger, budget, credits, unmatched. */
  reply_escalation: string;
  /** A pending drafted reply waiting to be read, if any. */
  draft_id: string | null;
  /** Status of the reply we sent or scheduled in answer to this one, if any. */
  reply_status: string | null;
};

export type SequenceStep = {
  step_number: number;
  label: string;
  delay_days: number;
  prompt: string;
  subject_hint: string;
  sent: number;
  opened: number;
  replied: number;
};

export type CampaignSequence = {
  id: string;
  node_id: string;
  name: string;
  mailbox_email: string | null;
  mailbox_is_fallback: boolean;
  enrolled: {
    total: number;
    active: number;
    held: number;
    completed: number;
    replied: number;
    bounced: number;
    unsubscribed: number;
    failed: number;
    declined?: number;
  };
  steps: SequenceStep[];
};

export type SendingStatus = {
  total: number;
  active: number;
  paused: number;
  completed: number;
  replied: number;
  bounced: number;
  unsubscribed: number;
  failed: number;
  /** Declined on the send review: never written to, and never will be. */
  declined?: number;
  has_mailbox: boolean;
};

/** Someone a finished run is holding: the lead, and where their sequence stands. */
export type HeldPerson = Lead & {
  node_id: string;
  /** 0 until the first email has gone out; above that, a sequence that stopped partway. */
  current_step: number;
  stopped_reason: string;
};

export type SendReview = {
  people: HeldPerson[];
  /** Each sequence's steps by node id: what an approved person goes on to receive. */
  steps: Record<string, { step_number: number; label: string; delay_days: number }[]>;
  mailbox: { email: string; display_name: string } | null;
  window: { timezone: string; start_hour: number; end_hour: number; weekends: boolean };
};

export type LeadPage = {
  schema: LeadField[];
  leads: Lead[];
  /** How many matched the current filter, versus how many exist at all. */
  filtered: number;
  total: number;
  stage_counts: Record<string, number>;
  limit: number;
  offset: number;
};

export type AccessRequest = {
  email: string;
  name?: string;
  company?: string;
  website?: string;
  use_case?: string;
  monthly_volume?: string;
};

/** Whether the closed-beta gate is on, and whether this account is through it. */
export type BetaStatus = { gated: boolean; has_access: boolean };

/** One address or domain this workspace will never email again. */
export type Suppression = {
  id: string;
  email: string;
  domain: string;
  /** manual, unsubscribed or bounced. */
  reason: string;
  note: string;
  created_at: string;
};

/** One row of the beta list, as an operator sees it. */
export type BetaRequest = {
  id: string;
  email: string;
  name: string;
  company: string;
  website: string;
  use_case: string;
  monthly_volume: string;
  status: 'pending' | 'invited' | 'redeemed' | 'declined';
  /** Set once invited. The only place a code is ever returned. */
  invite_code: string | null;
  invited_at: string | null;
  redeemed_at: string | null;
  created_at: string;
};

/**
 * Platform-wide usage, for the operator console.
 *
 * `credits_each` is null wherever nothing of that kind was produced. That is not the same
 * as free, and the UI has to say so rather than render a zero.
 */
export type PlatformUsage = {
  window_days: number;
  credit_usd: number;
  totals: {
    /** What the window cost us in vendor calls. */
    credits: number;
    usd: number;
    /** What customers were actually charged, which is a different number. */
    charged_credits: number;
    charged_usd: number;
    margin_credits: number;
    /** Null on a window with no cost: dividing there would report infinite margin. */
    margin_multiple: number | null;
    results_billed: number;
    events: number;
    campaigns: number;
    workspaces: number;
  };
  billed_by_result: {
    result: string;
    results: number;
    credits: number;
    usd: number;
    price_each: number;
  }[];
  by_operation: {
    provider: string;
    operation: string;
    unit_kind: string;
    events: number;
    units: number;
    credits: number;
    usd: number;
    share: number;
  }[];
  by_node_kind: {
    kind: string;
    events: number;
    campaigns: number;
    credits: number;
    usd: number;
    share: number;
  }[];
  results: Record<string, number>;
  cost_per_result: {
    result: string;
    count: number;
    credits_each: number | null;
    usd_each: number | null;
  }[];
  daily: { day: string; credits: number; events: number }[];
  by_campaign: {
    campaign_id: string;
    name: string;
    workspace: string;
    credits: number;
    charged: number;
    leads_qualified: number;
    contacts_found: number;
    emails_sent: number;
    replies_received: number;
    credits_per_qualified_lead: number | null;
    credits_per_contact: number | null;
  }[];
};

// ─── Endpoints ──────────────────────────────────────────────────────────────


// ─── Agent access (Settings › Connections, and the consent page) ────────────

export type AgentScope = 'okom:read' | 'okom:write' | 'okom:send';

export type ConnectInfo = {
  mcp_url: string;
  issuer: string;
  scopes: Record<AgentScope, string>;
};

export type PersonalToken = {
  id: string;
  name: string;
  prefix: string;
  scopes: AgentScope[];
  workspace_id: string | null;
  workspace_name?: string | null;
  expires_at: string | null;
  last_used_at: string | null;
  created_at: string;
  /** Present on the create response only. Never shown again. */
  token?: string;
};

export type AgentConnection = {
  id: string;
  client_id: string;
  client_name: string;
  client_uri: string;
  client_source: 'dcr' | 'cimd';
  scopes: AgentScope[];
  workspace_id: string | null;
  workspace_name?: string | null;
  created_at: string;
  last_used_at: string | null;
};

export type AgentAction = {
  id: string;
  user_email: string;
  user_name: string;
  client_name: string;
  tool: string;
  args: Record<string, unknown>;
  ok: boolean;
  error: string;
  credits_spent: number;
  duration_ms: number;
  created_at: string;
};

export type ConsentPreview = {
  client_id: string;
  client_name: string;
  redirect_host: string;
  is_loopback: boolean;
  scopes: AgentScope[];
  scope_descriptions: Record<AgentScope, string>;
  workspaces: { id: string; name: string }[];
};

export const api = {
  // Agent access
  connectInfo: () => request<ConnectInfo>('/agent-access/connect'),
  listTokens: () => request<PersonalToken[]>('/agent-access/tokens'),
  createToken: (body: {
    name: string;
    scopes: AgentScope[];
    workspace_id: string | null;
    expires_in_days: number | null;
  }) => request<PersonalToken>('/agent-access/tokens', { method: 'POST', body: JSON.stringify(body) }),
  revokeToken: (id: string) => request<void>(`/agent-access/tokens/${id}`, { method: 'DELETE' }),
  listConnections: () => request<AgentConnection[]>('/agent-access/connections'),
  revokeConnection: (id: string) =>
    request<void>(`/agent-access/connections/${id}`, { method: 'DELETE' }),
  agentActions: (workspaceId: string, limit = 50) =>
    request<AgentAction[]>(`/workspaces/${workspaceId}/agent-actions?limit=${limit}`),
  consentPreview: (signed: string) =>
    request<ConsentPreview>(`/oauth/consent?request=${encodeURIComponent(signed)}`),
  consentDecide: (body: {
    request: string;
    approve: boolean;
    scopes?: AgentScope[];
    workspace_id?: string | null;
  }) => request<{ redirect_to: string }>('/oauth/consent', { method: 'POST', body: JSON.stringify(body) }),
  me: () => request<CurrentUser>('/me'),

  listWorkspaces: () => request<Workspace[]>('/workspaces'),

  createWorkspace: (name: string, websiteUrl = '') =>
    request<Workspace>('/workspaces', {
      method: 'POST',
      body: JSON.stringify({ name, website_url: websiteUrl }),
    }),

  // Closed beta. The access request is the only unauthenticated call in the client.
  requestAccess: (body: AccessRequest) =>
    request<{ email: string; status: string }>(
      '/beta/access-requests',
      { method: 'POST', body: JSON.stringify(body) },
      { auth: false },
    ),

  betaStatus: () => request<BetaStatus>('/beta/status'),

  redeemInvite: (code: string) =>
    request<BetaStatus>('/beta/redeem', { method: 'POST', body: JSON.stringify({ code }) }),

  // Operator side of the beta. Admin only; the API returns 403 for everyone else.
  betaRequests: (status?: string) =>
    request<BetaRequest[]>(`/beta/requests${status ? `?status=${encodeURIComponent(status)}` : ''}`),

  betaInvite: (email: string) =>
    request<BetaRequest>('/beta/requests/invite', {
      method: 'POST',
      body: JSON.stringify({ email }),
    }),

  betaDecline: (email: string) =>
    request<BetaRequest>('/beta/requests/decline', {
      method: 'POST',
      body: JSON.stringify({ email }),
    }),

  // What the platform spent and what it produced. Admin only, and deliberately not scoped
  // to a workspace: pricing a result is a question about the whole estate.
  adminUsage: (days: number) => request<PlatformUsage>(`/admin/usage?days=${days}`),

  getWorkspace: (id: string) => request<Workspace>(`/workspaces/${id}`),

  providerKeys: (id: string) => request<{ provider: string; configured: boolean; source: string }[]>(`/workspaces/${id}/provider-keys`),

  saveProviderKey: (id: string, provider: string, apiKey: string, secret = '') =>
    request<{ provider: string; configured: boolean; source: string }[]>(`/workspaces/${id}/provider-keys/${provider}`, {
      method: 'PUT', body: JSON.stringify({ api_key: apiKey, secret }),
    }),

  updateWorkspace: (id: string, patch: Partial<Workspace>) =>
    request<Workspace>(`/workspaces/${id}`, { method: 'PATCH', body: JSON.stringify(patch) }),

  getBrand: (workspaceId: string) => request<Brand>(`/workspaces/${workspaceId}/brand`),

  updateBrand: (workspaceId: string, brandId: string, patch: Partial<Brand>) =>
    request<Brand>(`/workspaces/${workspaceId}/brand/${brandId}`, {
      method: 'PATCH',
      body: JSON.stringify(patch),
    }),

  researchBrand: (workspaceId: string, brandId: string) =>
    request<Brand>(`/workspaces/${workspaceId}/brand/${brandId}/research`, { method: 'POST' }),

  listMembers: (workspaceId: string) => request<Member[]>(`/workspaces/${workspaceId}/members`),

  removeMember: (workspaceId: string, userId: string) =>
    request<void>(`/workspaces/${workspaceId}/members/${userId}`, { method: 'DELETE' }),

  getCredits: (workspaceId: string) => request<CreditSummary>(`/workspaces/${workspaceId}/credits`),

  // Campaigns
  nodeKinds: (ws: string) =>
    request<{ kinds: NodeKind[] }>(`/workspaces/${ws}/campaigns/node-kinds`),

  listCampaigns: (ws: string) => request<Campaign[]>(`/workspaces/${ws}/campaigns`),

  createCampaign: (ws: string, name: string, goalPrompt = '') =>
    request<Campaign>(`/workspaces/${ws}/campaigns`, {
      method: 'POST',
      body: JSON.stringify({ name, goal_prompt: goalPrompt }),
    }),

  getCampaign: (ws: string, id: string) =>
    request<CampaignDetail>(`/workspaces/${ws}/campaigns/${id}`),

  getChat: (ws: string, id: string) => request<ChatTurn[]>(`/workspaces/${ws}/campaigns/${id}/chat`),

  /** With `onProgress`, the architect's steps stream in while it designs (`api/sse.py`). */
  sendChat: (
    ws: string,
    id: string,
    message: string,
    expectedLeads = 50,
    onProgress?: (step: DesignStep) => void,
  ) => {
    const path = `/workspaces/${ws}/campaigns/${id}/chat`;
    const init = { method: 'POST', body: JSON.stringify({ message, expected_leads: expectedLeads }) };
    return onProgress
      ? streamRequest<ChatReply, DesignStep>(path, init, onProgress)
      : request<ChatReply>(path, init);
  },

  saveBlueprint: (ws: string, id: string, graph: Graph, note = '') =>
    request<Blueprint>(`/workspaces/${ws}/campaigns/${id}/blueprint`, {
      method: 'PUT',
      body: JSON.stringify({ graph, note }),
    }),

  estimate: (ws: string, id: string, expectedLeads = 50) =>
    request<{
      /** What the customer will be charged: results delivered, at result prices. */
      total_credits: number;
      per_node: Record<string, number>;
      /** What the run costs us in vendor calls. Operator context, not a price. */
      cost_credits?: number;
      assumed_leads: number;
      balance: number;
      /** True when at least one contact can be paid for; a run pauses when it runs out. */
      affordable: boolean;
      result_price: number;
      covers_results: number | null;
    }>(`/workspaces/${ws}/campaigns/${id}/estimate?expected_leads=${expectedLeads}`),

  runCampaign: (ws: string, id: string, expectedLeads = 50) =>
    request<{ run: { id: string }; estimated_credits: number }>(
      `/workspaces/${ws}/campaigns/${id}/run?expected_leads=${expectedLeads}`,
      { method: 'POST' },
    ),

  pauseCampaign: (ws: string, id: string) =>
    request<Campaign>(`/workspaces/${ws}/campaigns/${id}/pause`, { method: 'POST' }),

  /**
   * One page of the lead table.
   *
   * Filtering, searching and sorting are all server side. The table used to fetch up to
   * 200 rows and slice them in the browser, which quietly started lying to the user the
   * moment a campaign found its 201st lead.
   */
  listLeads: (
    ws: string,
    id: string,
    opts: {
      stage?: string;
      q?: string;
      sort?: string;
      order?: 'asc' | 'desc';
      limit?: number;
      offset?: number;
    } = {},
  ) => {
    const params = new URLSearchParams();
    if (opts.stage) params.set('stage', opts.stage);
    if (opts.q) params.set('q', opts.q);
    if (opts.sort) params.set('sort', opts.sort);
    if (opts.order) params.set('order', opts.order);
    params.set('limit', String(opts.limit ?? 50));
    params.set('offset', String(opts.offset ?? 0));
    return request<LeadPage>(`/workspaces/${ws}/campaigns/${id}/leads?${params}`);
  },

  getLead: (ws: string, id: string, leadId: string) =>
    request<LeadDetail>(`/workspaces/${ws}/campaigns/${id}/leads/${leadId}`),

  campaignStats: (ws: string, id: string) =>
    request<CampaignStats>(`/workspaces/${ws}/campaigns/${id}/stats`),

  campaignSequences: (ws: string, id: string) =>
    request<CampaignSequence[]>(`/workspaces/${ws}/campaigns/${id}/sequences`),

  updateCampaign: (ws: string, id: string, patch: { name?: string; budget_credits?: number }) =>
    request<Campaign>(`/workspaces/${ws}/campaigns/${id}`, {
      method: 'PATCH',
      body: JSON.stringify(patch),
    }),

  deleteCampaign: (ws: string, id: string) =>
    request<void>(`/workspaces/${ws}/campaigns/${id}`, { method: 'DELETE' }),

  resumeCampaign: (ws: string, id: string) =>
    request<{ campaign: Campaign; restarted: string[] }>(
      `/workspaces/${ws}/campaigns/${id}/resume`,
      { method: 'POST' },
    ),

  /**
   * Download the lead table as CSV.
   *
   * Goes through fetch rather than a plain link because the API needs a bearer token,
   * which an `<a href>` cannot carry. The object URL is revoked straight after the click
   * so the tab does not hold the whole file for the rest of the session.
   */
  exportLeads: async (
    ws: string,
    id: string,
    filter: { stage?: string; q?: string } = {},
    fallbackName = 'leads.csv',
  ) => {
    const token = await getSessionToken();
    const params = new URLSearchParams();
    if (filter.stage) params.set('stage', filter.stage);
    if (filter.q) params.set('q', filter.q);
    const query = params.toString() ? `?${params}` : '';
    const response = await fetch(`${BASE}/workspaces/${ws}/campaigns/${id}/leads-export${query}`, {
      headers: token ? { Authorization: `Bearer ${token}` } : {},
      credentials: 'include',
    });
    if (!response.ok) {
      throw new ApiError(response.status, 'Error', 'Could not export these leads.');
    }

    // A `download` attribute overrides Content-Disposition on a blob URL, so the server's
    // campaign-named filename is read back out rather than lost to a generic "leads.csv".
    const disposition = response.headers.get('Content-Disposition') || '';
    const named = /filename="?([^";]+)"?/.exec(disposition);

    const url = URL.createObjectURL(await response.blob());
    const link = document.createElement('a');
    link.href = url;
    link.download = named?.[1] || fallbackName;
    link.click();
    URL.revokeObjectURL(url);
  },
  /**
   * What a node received, emitted, and dropped.
   *
   * The canvas shows "71 in -> 64 out"; this answers which 7 and why. Derived from the
   * ids a node run records in stats.emitted, so it needs no extra bookkeeping at run time.
   */
  nodeLeads: (ws: string, id: string, nodeId: string) =>
    request<NodeLeads>(`/workspaces/${ws}/campaigns/${id}/nodes/${nodeId}/leads`),

  /** Draft a real email for a lead without sending it. Omit leadId for a random one. */
  previewEmail: (ws: string, id: string, opts: { step?: number; leadId?: string } = {}) => {
    const params = new URLSearchParams();
    if (opts.step) params.set('step', String(opts.step));
    if (opts.leadId) params.set('lead_id', opts.leadId);
    const query = params.toString();
    return request<EmailPreview>(
      `/workspaces/${ws}/campaigns/${id}/preview-email${query ? `?${query}` : ''}`,
    );
  },

  /**
   * The latest run as a log, newest first: every search, page read and model call the
   * agent made, and every node starting, finishing or stopping for a person.
   */
  campaignActivity: (ws: string, id: string, limit = 80) =>
    request<RunActivity>(`/workspaces/${ws}/campaigns/${id}/activity?limit=${limit}`),

  /** What the latest run dropped at each step, with the reasons and a few names each. */
  campaignDropped: (ws: string, id: string) =>
    request<DroppedSummary>(`/workspaces/${ws}/campaigns/${id}/dropped`),

  sendingStatus: (ws: string, id: string) =>
    request<SendingStatus>(`/workspaces/${ws}/campaigns/${id}/sending`),

  /**
   * Everyone a finished run is holding, for a person to approve or decline one by one.
   * There is deliberately no client call that arms everyone at once: the app sends only
   * to people someone said yes to.
   */
  sendReview: (ws: string, id: string) =>
    request<SendReview>(`/workspaces/${ws}/campaigns/${id}/sending/review`),

  /** Start sending to the approved and drop the declined. Irreversible for the approved. */
  decideSending: (ws: string, id: string, decision: { approve: string[]; decline: string[] }) =>
    request<{ released: number; declined: number }>(
      `/workspaces/${ws}/campaigns/${id}/sending/decide`,
      { method: 'POST', body: JSON.stringify(decision) },
    ),

  /** Explicitly re-arm a sequence only after every enrolment has completed. */
  restartSending: (ws: string, id: string) =>
    request<{ restarted: number }>(`/workspaces/${ws}/campaigns/${id}/sending/restart`, {
      method: 'POST',
    }),


  listApprovals: (ws: string, id: string) =>
    request<Approval[]>(`/workspaces/${ws}/campaigns/${id}/approvals`),

  resolveApproval: (ws: string, id: string, approvalId: string, leadIds: string[], approve = true) =>
    request<{ approved: number; rejected: number }>(
      `/workspaces/${ws}/campaigns/${id}/approvals/${approvalId}`,
      { method: 'POST', body: JSON.stringify({ lead_ids: leadIds, approve }) },
    ),

  // Dashboard and inbox
  overview: (ws: string) => request<WorkspaceOverview>(`/workspaces/${ws}/overview`),

  inbox: (
    ws: string,
    opts: {
      campaignId?: string;
      unreadOnly?: boolean;
      label?: ReplyLabel | '';
      needsHuman?: boolean;
      limit?: number;
      offset?: number;
    } = {},
  ) => {
    const params = new URLSearchParams();
    if (opts.campaignId) params.set('campaign_id', opts.campaignId);
    if (opts.unreadOnly) params.set('unread_only', 'true');
    if (opts.label) params.set('label', opts.label);
    if (opts.needsHuman) params.set('needs_human', 'true');
    params.set('limit', String(opts.limit ?? 50));
    params.set('offset', String(opts.offset ?? 0));
    return request<{ total: number; messages: InboxMessage[] }>(`/workspaces/${ws}/inbox?${params}`);
  },

  markInboxRead: (ws: string, messageId: string, read = true) =>
    request<void>(`/workspaces/${ws}/inbox/${messageId}/read?read=${read}`, { method: 'POST' }),

  inboxThread: (ws: string, messageId: string) =>
    request<ThreadMessage[]>(`/workspaces/${ws}/inbox/${messageId}/thread`),

  // Reply drafts written by the negotiator
  listReplyDrafts: (ws: string, campaignId?: string) =>
    request<ReplyDraft[]>(
      `/workspaces/${ws}/inbox/drafts${campaignId ? `?campaign_id=${campaignId}` : ''}`,
    ),

  resolveReplyDraft: (
    ws: string,
    draftId: string,
    body: { approve: boolean; subject?: string; body_html?: string },
  ) =>
    request<{ status: 'scheduled' | 'rejected'; message_id?: string }>(
      `/workspaces/${ws}/inbox/drafts/${draftId}`,
      { method: 'POST', body: JSON.stringify(body) },
    ),

  // Mailboxes
  listMailboxes: (ws: string) => request<Mailbox[]>(`/workspaces/${ws}/mailboxes`),

  connectMailbox: (ws: string, body: Record<string, unknown>) =>
    request<Mailbox>(`/workspaces/${ws}/mailboxes`, {
      method: 'POST',
      body: JSON.stringify(body),
    }),

  /**
   * Sending controls only: cap, warm-up and paused/active. Credentials are verified by
   * logging in before they are stored, so changing those means reconnecting instead.
   */
  updateMailbox: (ws: string, id: string, body: Record<string, unknown>) =>
    request<Mailbox>(`/workspaces/${ws}/mailboxes/${id}`, {
      method: 'PATCH',
      body: JSON.stringify(body),
    }),

  deleteMailbox: (ws: string, id: string) =>
    request<void>(`/workspaces/${ws}/mailboxes/${id}`, { method: 'DELETE' }),

  // Suppression list: who this workspace will never email again, and why.
  listSuppressions: (ws: string) => request<Suppression[]>(`/workspaces/${ws}/suppressions`),

  addSuppression: (ws: string, body: { email?: string; domain?: string; note?: string }) =>
    request<Suppression[]>(`/workspaces/${ws}/suppressions`, {
      method: 'POST',
      body: JSON.stringify(body),
    }),

  removeSuppression: (ws: string, id: string) =>
    request<void>(`/workspaces/${ws}/suppressions/${id}`, { method: 'DELETE' }),

  /**
   * Creates the mailbox row and returns where to send the browser for Google consent.
   * The mailbox exists in a paused state until the callback completes, so an abandoned
   * consent is visible rather than silent.
   */
  startGoogleOAuth: (ws: string, body: Record<string, unknown>) =>
    request<{ authorization_url: string; mailbox_id: string }>(
      `/workspaces/${ws}/mailboxes/google/start`,
      { method: 'POST', body: JSON.stringify(body) },
    ),
};
