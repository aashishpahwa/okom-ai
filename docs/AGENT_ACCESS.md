# Agent access: the Okom MCP server

Plan for making Okom usable from Claude, Codex and any other MCP client, so a customer
can run their outbound from wherever they already work. Written 2026-09-08 against `main`
at `15c3797`.

**Status:** phases 0 to 2 are built on this branch: `api/mcp/`, `api/services/`,
`core/repositories/agent_access.py`, the `20260908000100_agent_access.sql` migration,
Settings › Connections, `/connect/authorize`, the Traefik router, and
`tests/test_agent_access.py`, and the homepage section (`Agents` in `Landing.tsx`). The
transport was also driven over real HTTP with the SDK's own client against the dev
database (discovery documents, the 401 contract, 41 tools, prompts, the resource). Not yet
done: a live check against Claude.ai, `claude mcp login` and `codex mcp login` on the
pilot host; the ten-question eval set; a per-grant daily credit ceiling. The sections below are the design
as built; where the build differed from the plan, the text was updated.

## The one-paragraph version

Okom ships a remote MCP server at `https://okom.ai/mcp`, mounted inside the existing
FastAPI process, speaking streamable HTTP. It exposes the product's real operations as
about forty typed tools that call the same repository and service functions the web app
calls, under the same tenancy gate and the same credit guards. Two credentials get you in:
an OAuth 2.1 grant (what Claude.ai, Claude Code and Codex do when a user clicks Connect)
or a personal access token (what a script or a `.mcp.json` does). Okom is its own OAuth
authorization server because Neon Auth is managed and cannot be extended; the consent
screen is a page in the SPA that reuses the Better Auth session. Everything that puts
mail on the wire sits behind a separate `okom:send` scope the user can withhold.

## Why this shape

### What the codebase already gives us

- **The API is already the product.** Every screen is a thin client over
  `api/routers/*.py`; there is no logic hidden in React. The tool surface can be read
  straight off the route table (see the appendix).
- **Tenancy is one dependency.** `api/deps.py:get_workspace_context` is the only gate,
  and it is a function call, not middleware, so tools can use it unchanged.
- **Credit guards are in the call path, not the UI.** `ensure_affordable` runs before
  the architect and before a run (`api/routers/campaigns.py:145,264`), so an agent cannot
  spend what a human could not.
- **The architect is request/response.** `POST .../chat` blocks and returns one JSON
  body; no SSE to bridge. It is the hero tool.
- **`GET /node-kinds` is already a machine-readable catalogue** of what a campaign can
  be built from, including config JSON schemas. It becomes an MCP resource for free.
- **Blueprints are data, validated server-side twice.** An agent that authors a graph
  directly goes through `save_blueprint` and `bp.validate` like a human in `FlowEditor`.

### What it does not give us

- **No non-browser credential exists.** `api/auth.py:get_current_user` accepts a Better
  Auth JWT or, outside production, an `X-Dev-User` header. Nothing else. This is the
  bulk of the new work.
- **Neon Auth is managed Better Auth.** We cannot install Better Auth's OAuth provider
  or MCP plugins, so we cannot make the identity provider issue MCP tokens. Okom has to
  be the authorization server for its own MCP resource, and delegate only the "is this
  person signed in" step to Neon Auth.
- **Traefik strips `/api`.** Well-known OAuth documents must live at the origin root, so
  the MCP surface needs its own Traefik router.

### Client landscape (verified 2026-09-08)

| Client | Adds a remote server with | Auth it can do |
|---|---|---|
| Claude.ai / Claude Desktop custom connector | URL in Settings › Connectors; optional client id + secret | OAuth with dynamic client registration, or pre-registered client. No header field. Traffic comes from Anthropic's IPs. |
| Claude Code | `claude mcp add --transport http okom https://okom.ai/mcp` or `.mcp.json` | OAuth (`claude mcp login okom` or `/mcp`), or `--header "Authorization: Bearer …"` |
| Codex CLI / app | `codex mcp add okom --url https://okom.ai/mcp` | OAuth (`codex mcp login okom`), prefers Client ID Metadata Documents, falls back to DCR; or `bearer_token_env_var` |
| Anything else (Cursor, ChatGPT connectors, scripts) | URL | Same two paths |

Two consequences. Claude.ai's connector has no way to send a static header, so **OAuth
is not optional** if we want the biggest audience. And CLIs and scripts want a
copy-paste token, so **PATs are not optional either**. Both hit the same verifier.

The MCP authorization spec (2025-11-25) requires: RFC 9728 protected resource metadata,
RFC 8414 authorization server metadata, PKCE S256, RFC 8707 `resource` binding, exact
redirect URI matching, and one of CIMD / DCR / pre-registration. DCR is now "MAY, for
backwards compatibility" and CIMD is "SHOULD". We do DCR first because that is what the
Claude clients use today, and add CIMD in the same phase because Codex prefers it and the
cost is one branch in `get_client`.

## Architecture

```
Claude.ai / Claude Code / Codex / script
        │  Authorization: Bearer <opaque access token | okom_pat_…>
        ▼
Traefik  Host(okom.ai) && (PathPrefix(/mcp) || PathPrefix(/oauth) || PathPrefix(/.well-known/oauth))
        │  no strip-prefix; the existing /api router is untouched
        ▼
api container (same image, same process as the REST API)
  /mcp                                   MCPServer.streamable_http_app()   ← mcp>=2.2
  /.well-known/oauth-protected-resource/mcp   RFC 9728, generated by the SDK
  /.well-known/oauth-protected-resource       same document, bare path — MCP is the
                                               only protected resource this origin has
  /.well-known/oauth-authorization-server     RFC 8414, generated by the SDK
  /oauth/authorize  /oauth/token  /oauth/register  /oauth/revoke
  /oauth/consent  (ours: the SPA posts the user's decision here with a Better Auth JWT)
        │
        ▼
api/mcp/tools/*.py  →  api/services/*.py  →  core/repositories/*  →  Postgres
                                            (the routers call the same services)
```

- **Same process, same image.** The tools import repositories directly; there is no
  HTTP-to-self hop and no second deployment. If MCP traffic ever needs isolating, the
  same image with `command: uvicorn api.mcp_app:app` becomes a second compose service.
  Not now.
- **Stateless transport.** `MCPServer(..., stateless_http=True, json_response=False)`.
  Stateless means a second API replica needs no sticky sessions; SSE-on-POST (the
  `json_response=False` half) is what lets a long tool call stream progress
  notifications, which is how the architect's 30 to 90 second call survives client
  timeouts.
- **Lifespan.** Mounting disables the SDK's own lifespan; `api/main.py`'s lifespan must
  enter `mcp.session_manager.run()` next to `db.get_pool()`.
- **Transport security.** The SDK rejects every request with 421 unless the public host
  is allow-listed: `TransportSecuritySettings(allowed_hosts=[…])` from a new
  `MCP_ALLOWED_HOSTS` setting. The container's uvicorn also needs
  `--proxy-headers --forwarded-allow-ips='*'` (Traefik terminates TLS) or every OAuth
  redirect is built as `http://`.

## Authentication and authorization

### Two credentials, one verifier

`api/mcp/auth.py:OkomTokenVerifier.verify_token(token)`:

1. `okom_pat_…` prefix → look up `personal_access_tokens` by `sha256(token)`, check
   `revoked_at` and `expires_at`, bump `last_used_at`, return
   `AccessToken(subject=user_id, scopes=…, resource=MCP_PUBLIC_URL)`.
2. Otherwise → look up `oauth_tokens` (kind `access`) by hash, same checks, walk to its
   `oauth_grants` row to confirm the grant is not revoked.
3. Anything else, including a Better Auth JWT, returns `None` → 401 with
   `WWW-Authenticate: Bearer resource_metadata="https://okom.ai/.well-known/oauth-protected-resource/mcp", scope="okom:read okom:write"`.

Better Auth JWTs are deliberately refused at `/mcp`: the spec forbids accepting tokens
minted for another audience, and it keeps a leaked browser token from becoming an agent
credential. `AUTH_DEV_MODE` and `X-Dev-User` never apply to `/mcp`.

Inside a tool, `current_actor()` turns the SDK's `get_access_token()` into the existing
`CurrentUser` (via `app_users`), so `workspaces.require_member` and every repository
call see exactly what they see from the REST API. Tests set `actor_override`.

### Scopes

| Scope | Grants | Examples |
|---|---|---|
| `okom:read` | look, never spend | list campaigns, search leads, inbox, stats, credits, node kinds |
| `okom:write` | change state and spend credits, but nothing leaves the building | create campaign, plan with the architect, save blueprint, run (research and enrich), resolve lead approvals, edit settings, preview an email |
| `okom:send` | put mail on the wire | start sending, restart a sequence, approve a reply draft |

`scopes_supported` in the resource metadata is `okom:read okom:write` (the spec wants
this to be the minimal useful set; clients request exactly it). `okom:send` is offered
on the consent screen, on by default, visibly untickable, and a tool that needs it and
lacks it returns a tool error saying so and pointing at the app. PATs pick scopes at
creation.

### Okom as authorization server

The SDK ships the endpoints given an `OAuthAuthorizationServerProvider`; we implement it
over Postgres in `api/mcp/oauth_provider.py`.

| Endpoint | Who serves it | Notes |
|---|---|---|
| `POST /oauth/register` | SDK (DCR) | Store the client. Cap unregistered clients per IP per hour; expire clients unused for 30 days. |
| `GET /oauth/authorize` | SDK → `provider.authorize()` | Validates client, PKCE, redirect URI, `resource`. Returns a redirect to the SPA: `https://okom.ai/connect/authorize?request=<Fernet-signed, 10 min TTL>` (the same signed-state pattern as the Gmail flow in `api/routers/mailboxes.py:177`). |
| SPA `/connect/authorize` | web | If signed out, go through `/login` and come back. Show client name, redirect host (loud warning for `localhost`, per spec), scope checkboxes, optional "only this workspace" picker. |
| `POST /oauth/consent` | ours, Better Auth JWT required | Verifies the signed request, mints an authorization code (256 bits, hashed at rest, 60 s TTL) bound to user + client + PKCE challenge + resource + granted scopes, returns the client's redirect URL with `code`, `state` and `iss` (RFC 9207, which Codex likes). |
| `POST /oauth/token` | SDK → `exchange_authorization_code` / `exchange_refresh_token` | Access token 1 h, refresh token 30 d, both opaque and hashed, refresh rotated on every use, old refresh token invalidated. |
| `POST /oauth/revoke` | SDK → `revoke_token` | Revokes the whole grant. |
| `GET /.well-known/oauth-authorization-server` | SDK | Add `client_id_metadata_document_supported: true` once CIMD lands. |

**CIMD** (Client ID Metadata Documents): in `get_client`, a `client_id` that is an
`https://` URL with a path is fetched (https only, public IP only, 5 s, 16 KB cap,
cached by HTTP headers), its `client_id` field must equal the URL, and it is synthesised
into the same client record DCR would have produced. This is one method, not a new
subsystem.

**Loopback redirects.** CLI clients register `http://127.0.0.1:<port>/callback`. Per
RFC 8252 the port may vary; match host and path exactly and allow any port for loopback
hosts only.

### Personal access tokens

`okom_pat_` + 32 random bytes base64url. Shown once. Stored as sha256, with the first
eight characters kept as a display prefix. Name, scopes, optional expiry (default 90
days), `last_used_at`, revoke. Created and listed in Settings › Connections.

### Data model

Migration `db/migrations/20260908000100_agent_access.sql`, multi-tenant from row zero
like the rest:

```
oauth_clients            client_id pk, client_secret_hash, client_name, client_uri,
                         redirect_uris text[], grant_types text[], token_endpoint_auth_method,
                         source ('dcr' | 'cimd'), metadata jsonb, created_at, last_used_at
oauth_grants             id, user_id → app_users, client_id → oauth_clients, scopes text[],
                         workspace_id null (null = every workspace the user belongs to),
                         created_at, revoked_at, last_used_at
oauth_authorization_codes code_hash pk, grant_id, code_challenge, redirect_uri, resource,
                         expires_at, used_at
oauth_tokens             token_hash pk, grant_id, kind ('access' | 'refresh'), resource,
                         expires_at, revoked_at, created_at
personal_access_tokens   id, user_id, name, token_hash unique, prefix, scopes text[],
                         workspace_id null, expires_at, revoked_at, last_used_at, created_at
agent_actions            id, workspace_id, user_id, credential ('grant:<id>' | 'pat:<id>'),
                         client_name, tool, args jsonb (secrets stripped), ok bool,
                         error text, credits_spent int, duration_ms, created_at
```

`agent_actions` is the audit trail. The product promise is that every agent shows its
work; that has to hold for Claude acting on a customer's behalf too. It also feeds a
"what did Claude do today" panel later.

## Tool surface

Naming: `okom_<verb>_<resource>`, snake_case, prefixed so it coexists with other
servers. Every tool takes `workspace_id`; when omitted and the caller belongs to exactly
one workspace, that one is used. Every list tool takes `limit` (default 25, max 100)
and `offset`, and returns `total`, `has_more`, `next_offset`. Every tool declares
annotations, returns a typed model (the SDK publishes `outputSchema` and a text
rendering from the return annotation), and never returns a mailbox secret, an
encrypted column, or a raw jsonb blob longer than a screen.

### Read (`okom:read`)

| Tool | Backs onto |
|---|---|
| `okom_whoami` | `/me` + `workspaces.list_for_user` + balances. The first call every session makes. |
| `okom_list_workspaces` | `GET /workspaces` |
| `okom_get_overview` | `GET /workspaces/{id}/overview` |
| `okom_get_credits` | `GET /workspaces/{id}/credits` |
| `okom_list_node_kinds` | `registry.describe_all()` (also the `okom://node-kinds` resource) |
| `okom_list_campaigns` | `GET .../campaigns` |
| `okom_get_campaign` | `GET .../campaigns/{id}` (blueprint, run, node runs, budget, lead count) |
| `okom_get_campaign_chat` | `GET .../chat` |
| `okom_estimate_campaign` | `GET .../estimate?expected_leads=` |
| `okom_get_campaign_stats` | `GET .../stats` |
| `okom_search_leads` | `leads.search_for_campaign` (stage, q, sort, order, paging) |
| `okom_get_lead` | `GET .../leads/{id}` with timeline |
| `okom_get_node_leads` | `GET .../nodes/{id}/leads` (in / out / dropped) |
| `okom_list_sequences` | `GET .../sequences` |
| `okom_get_sending_status` | `GET .../sending` |
| `okom_list_approvals` | `GET .../approvals` |
| `okom_list_inbox` | `analytics.inbox` (campaign, unread, label, needs_human) |
| `okom_get_thread` | `GET .../inbox/{id}/thread` |
| `okom_list_reply_drafts` | `replies.pending_drafts` |
| `okom_list_mailboxes` | `sequences.list_mailboxes`, secrets stripped |
| `okom_get_brand` | `GET .../brand` |
| `okom_get_settings` | workspace row: timezone, window, weekends, auto-send labels |
| `okom_list_suppressions` | `GET .../suppressions` |

### Write (`okom:write`)

| Tool | Notes |
|---|---|
| `okom_create_campaign` | name, goal_prompt |
| `okom_plan_campaign` | **The hero.** message + expected_leads → reply, questions, blueprint, estimate, credits_spent. Wraps `run_architect` exactly as `POST .../chat` does, including `ensure_affordable(30)` and saving the blueprint as an agent-authored version. Relays each step the architect reports (`on_progress`) as `report_progress`, and the latest one again every 10 s while a model call is slow. |
| `okom_save_blueprint` | A user-authored graph; server validates. Lets Claude edit the graph directly when the architect's version needs one change. |
| `okom_update_campaign` | rename, budget_credits |
| `okom_run_campaign` | Same guards as `POST .../run`. Research and enrichment spend credits; nothing is sent until `okom_start_sending`. |
| `okom_pause_campaign` / `okom_resume_campaign` | |
| `okom_delete_campaign` | `destructiveHint: true`, refuses while running, requires `confirm: true`. |
| `okom_preview_email` | Drafts the real email for one lead and step; costs credits, says so. |
| `okom_resolve_approval` | approve a subset of the offered leads, or reject |
| `okom_mark_reply_read` | |
| `okom_update_settings` | window, timezone (validated as today), weekends, auto-send labels; admin role |
| `okom_update_brand` / `okom_research_brand` | |
| `okom_add_suppression` | |

### Send (`okom:send`)

| Tool | Notes |
|---|---|
| `okom_start_sending` | The one irreversible action in the product. Without `confirm: true` it returns the preview (held enrolments, mailbox, window, cap) and does nothing. With it, arms the enrolments. `openWorldHint: true`. |
| `okom_restart_sequence` | Same two-step shape. |
| `okom_resolve_reply_draft` | approve (optionally with edited subject/body) or reject. Approve schedules a real send, so it needs `okom:send`; reject needs only `okom:write`. |

### Not exposed, on purpose

Connecting a mailbox (needs a password or a browser OAuth dance), removing members,
creating workspaces (beta-gated), the beta operator endpoints, the unsubscribe pages,
and anything that returns a credential.

### Resources and prompts

- Resources: `okom://node-kinds` (the catalogue), `okom://workspaces/{id}/brand`
  (so a client can pin the brand voice into context without a tool call).
- Prompts: `plan_campaign` ("Here is my brief. Plan it, ask me what you need, show me
  the estimate, and do not run it until I say so.") and `triage_inbox` ("Read every reply
  that needs a human, summarise, and draft nothing."). Prompts are how a customer gets a
  good first run without knowing the tool names.

### Errors

`OutreachError` subclasses map to tool errors with the same message plus a next step:
`InsufficientCredits` → balance, required, and the billing URL; `Forbidden` → "you are
not a member of that workspace; call okom_whoami"; a missing scope → the scope name and
"reconnect from Settings › Connections to grant it". Never a stack trace.

## Frontend

### Settings › Connections (new tab)

- **Connect an agent.** The MCP URL with a copy button and one-line instructions for
  Claude.ai (paste the URL as a custom connector), Claude Code (`claude mcp add
  --transport http okom https://okom.ai/mcp`), Codex (`codex mcp add okom --url
  https://okom.ai/mcp`) and "any MCP client". Voice rules apply: no "seamless", a noun
  and a number in every claim.
- **Connected agents.** One row per live `oauth_grants`: client name, scopes, workspace
  restriction, created, last used, Revoke. Periwinkle `waiting` badge is wrong here;
  these are plain ink rows with a red destructive button.
- **Personal access tokens.** Create (name, scopes, expiry), the token shown once in a
  modal with a copy button, then the list with prefix, last used, Revoke.
- **Recent agent actions.** The last fifty `agent_actions` rows for the workspace, so
  "what did Claude do" is answerable in the app.

### `/connect/authorize` (public route, session required)

The consent screen. Client name, the redirect host in mono (with the warning copy when
it is `localhost`), scope checkboxes with the three plain-language descriptions from
the table above, the workspace picker, Approve and Deny. Deny redirects back with
`error=access_denied`. The page is small, on cream, one serif-italic line: "Claude is
asking to work in your Okom."

### Homepage (after the server exists)

A section between the swarm and how-it-works, eyebrow `03 · your agent, our agents`,
title "run it from Claude." with the italic "or Codex, or a script." Three code lines,
one per client, and one sentence: "Forty tools, the same guards as the app, and every
action written to a log you can read." No screenshot until there is a real one. This is
a follow-up once phase 2 has been used from Claude.ai for real; the homepage should not
promise it before then.

## Phases

### Phase 0: spike (1 to 2 days)

Prove the transport and the ergonomics before touching auth for real.

- Add `mcp>=2.2` as a new optional group `agent-access` in `pyproject.toml`.
- `api/mcp/server.py` with `MCPServer("okom_mcp", stateless_http=True)`, mounted at
  `/mcp` in `api/main.py`, lifespan entered.
- A throwaway verifier that accepts a single `MCP_DEV_TOKEN` env var and maps it to a
  user id.
- Five read tools: whoami, list_campaigns, get_campaign, search_leads, list_inbox.
- Drive it from MCP Inspector and from Claude Code with `--header`. Fix what is awkward
  (argument names, response size, pagination) while it is cheap.

Exit: a Claude Code session answers "which of my campaigns has replies I have not read"
correctly against the dev database.

### Phase 1: PATs and the full read/write surface (about a week)

- Migration for `personal_access_tokens` and `agent_actions`.
- `OkomTokenVerifier` (PAT branch), `current_actor()`, the audit decorator that writes
  `agent_actions` around every tool.
- Extract the router logic that is more than a repository call into `api/services/`
  (`campaigns.plan`, `campaigns.run`, `campaigns.resume`, `sending.start`,
  `approvals.resolve`, `replies.resolve_draft`) and make the routers call them. This is
  the refactor that keeps the two surfaces from drifting.
- All read and write tools, scope checks, progress on `okom_plan_campaign`.
- Settings › Connections with the PAT half; the Connect instructions.
- Traefik router in both compose files; `MCP_PUBLIC_URL`, `MCP_ALLOWED_HOSTS`; uvicorn
  proxy flags in the Dockerfile.
- Tests: `tests/test_mcp_tools.py` over the SDK's in-memory client with `current_actor`
  patched (tenancy, scope refusal, pagination, audit rows); `tests/test_mcp_http.py`
  over httpx ASGI for the 401 contract and a PAT round trip.

Exit: a customer on the pilot creates a PAT, adds Okom to Claude Code, and plans and
runs a campaign without opening the app. Sending still happens in the app because
`okom:send` tools exist but the PAT UI is the only way to get the scope.

### Phase 2: OAuth (about a week)

- Migration for `oauth_clients`, `oauth_grants`, `oauth_authorization_codes`,
  `oauth_tokens`.
- `OkomAuthorizationServerProvider` with DCR, PKCE, refresh rotation, revocation, RFC
  9207 `iss`, loopback port matching, client expiry, rate limits on `/oauth/register`
  and `/oauth/token`.
- `/connect/authorize` in the SPA and `POST /oauth/consent`.
- Connected agents list and Revoke in Settings.
- CIMD in `get_client` plus the metadata flag.
- Tests: `tests/test_mcp_oauth.py` walks register → authorize → consent → token → tool
  call → refresh → revoke → 401, and the negative cases (bad PKCE, reused code, wrong
  `resource`, wrong redirect).
- Manual verification against all three: Claude.ai custom connector, `claude mcp login
  okom`, `codex mcp login okom`.

Exit: a Claude.ai user adds `https://okom.ai/mcp`, signs in once, and triages their inbox
from the chat window.

### Phase 3: polish (a few days, can trail)

- Resources and prompts.
- Recent agent actions panel.
- `docs/AGENT_ACCESS.md` becomes the customer-facing developer page copy.
- The homepage section.
- Ten-question eval set per the MCP builder guide, run against a seeded workspace on a
  Neon branch, so a tool description change that makes Claude worse is caught.
- Contributor notes: where the tools live, the "same service function as the router"
  rule, and the "never accept a Better Auth JWT at /mcp" rule.

## Risks and how the plan handles them

| Risk | Handling |
|---|---|
| The architect call exceeds a client's tool timeout | Progress notifications every 10 s on the SSE response; the spec says clients reset their timer on progress. Measured in phase 0. |
| DCR endpoint abused to fill the table | Per-IP rate limit, 30-day expiry of unused clients, clients hold no secrets of ours. |
| A token restricted to one workspace still lists others | `workspace_id` on the grant is enforced in `current_actor()`, which filters `list_for_user` and refuses other ids before `require_member` runs. Tested. |
| Two replicas of the API | Stateless transport; tokens are in Postgres, not memory; no in-process state anywhere in `api/mcp/`. |
| Tool logic drifts from the router | The service extraction in phase 1. A tool that reimplements a router is a review reject. |
| An agent burns credits in a loop | Same `ensure_affordable` and campaign budgets as the app; `agent_actions` records credits per call; a per-grant daily credit ceiling is a one-column follow-up if a pilot customer asks. |
| Prompt injection via lead data or inbound mail read through a tool | The agent reads the same untrusted text a human does. Tools return data, never instructions; reply bodies are returned as text, not rendered. This is the client's problem to solve, and the doc page says so. |
| CIMD fetch used for SSRF | https only, resolved IP must be public, 5 s, 16 KB, no redirects. |

## Decisions to confirm

1. **URL.** `https://okom.ai/mcp` with its own Traefik router (recommended) rather than
   `https://okom.ai/api/mcp`. The root well-known documents force a root router either way.
2. **`okom:send` default on the consent screen.** Recommended on, so the common case is
   one click, with the checkbox visible so a cautious user can withhold it.
3. **Workspace restriction at consent.** Recommended yes in phase 2; it is one nullable
   column and one picker, and Team plan customers will ask for it.
4. **Separate container.** Recommended no until measured.

## Appendix: the route table the tools are read from

Generated from `api/routers/*.py` on 2026-09-08. Public paths are these with `/api` in
front of them on the pilot.

| Router | Routes |
|---|---|
| `workspaces.py` (`/workspaces`) | `GET ""`, `POST ""`, `GET /{id}`, `PATCH /{id}`, `GET /{id}/members`, `DELETE /{id}/members/{user}`, `GET /{id}/brand`, `GET /{id}/brands`, `PATCH /{id}/brand/{brand}`, `POST /{id}/brand/{brand}/research`, `GET /{id}/credits`, `GET /{id}/overview`, `GET /{id}/inbox`, `POST /{id}/inbox/{msg}/read`, `GET /{id}/inbox/drafts`, `GET /{id}/inbox/{msg}/thread`, `POST /{id}/inbox/drafts/{approval}` |
| `campaigns.py` (`/workspaces/{id}/campaigns`) | `GET /node-kinds`, `GET ""`, `POST ""`, `GET /{c}`, `GET /{c}/chat`, `POST /{c}/chat`, `PUT /{c}/blueprint`, `GET /{c}/estimate`, `POST /{c}/run`, `POST /{c}/pause`, `POST /{c}/resume`, `PATCH /{c}`, `DELETE /{c}`, `GET /{c}/leads`, `GET /{c}/leads-export`, `GET /{c}/leads/{lead}`, `GET /{c}/stats`, `GET /{c}/sequences`, `GET /{c}/nodes/{node}/leads`, `GET /{c}/preview-email`, `GET /{c}/sending`, `POST /{c}/sending/start`, `POST /{c}/sending/restart`, `GET /{c}/approvals`, `POST /{c}/approvals/{approval}` |
| `mailboxes.py` | `GET/POST /workspaces/{id}/mailboxes`, `PATCH/DELETE /workspaces/{id}/mailboxes/{m}`, `POST /workspaces/{id}/mailboxes/google/start`, `GET /oauth/google/callback`, `GET/POST /workspaces/{id}/suppressions`, `GET/POST /u/{token}` |
| `beta.py` (`/beta`) | `POST /access-requests`, `GET /status`, `POST /redeem` |

Note the existing `GET /oauth/google/callback` lives under the stripped `/api` prefix,
so the new root-level `/oauth/*` router does not collide with it.
