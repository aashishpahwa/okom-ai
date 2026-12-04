# Deploying Okom

The manually shipped, self-hosted Postgres pilot has its own operator runbook at
[`deploy/PILOT.md`](../deploy/PILOT.md). The routes below describe the original Neon-backed
deployment and remain unchanged.

Target: a Hostinger VPS (KVM 2, Ubuntu 24.04, Docker + Traefik).

That box already runs `traefik`, `searxng`, `hermes-agent`, `matrix_xsign_bootstrap` and
`openclaw`. Everything here is additive — a separate Compose project on its own bridge
network, publishing no host ports. It does not touch the existing stacks.

## What serves what

One hostname, two routers, split by path. The API has no `/api` prefix of its own — its
routes are `/health`, `/me`, `/workspaces/...` — so Traefik strips the prefix before
forwarding, and the SPA router runs at a lower priority because its rule matches everything.

| Route | Goes to |
|---|---|
| `https://<host>/api/*` | `api` container, prefix stripped |
| `https://<host>/mcp`, `/oauth/*`, `/.well-known/oauth-*` | `api` container, nothing stripped (the agent door; see [`AGENT_ACCESS.md`](AGENT_ACCESS.md)) |
| `https://<host>/*` | `web` container (nginx serving the built SPA) |

The agent door has its own router because OAuth discovery documents must sit at the origin
root, and MCP clients (Claude.ai, Claude Code, Codex) are told the plain
`https://<host>/mcp` address. The compose files derive `PUBLIC_URL`, `PUBLIC_WEB_URL` and
`MCP_ALLOWED_HOSTS` from `PUBLIC_URL` and `PUBLIC_HOST`, so there is nothing extra to set;
the API refuses to build the MCP app in production without the host allow-list.

TLS is issued by the existing `letsencrypt` resolver over the HTTP challenge, so port 80
must stay reachable. Using the VPS's own hostname avoids any DNS work; a custom domain
needs an A record to `<your-server-ip>` first.

## Two routes

| | Panel ("add project") | SSH |
|---|---|---|
| Compose file | `deploy/docker-compose.hostinger.yml` | `deploy/docker-compose.yml` |
| Images | pulled from GHCR | built on the box |
| Needs source on VPS | no | yes |
| Needs CI to have run | yes | no |

**Route A — the panel.** Paste the *contents* of `deploy/docker-compose.hostinger.yml`
into Docker Manager. Do **not** point the panel at the GitHub URL: it fetches
`docker-compose.yaml` from the repo root on the `master` branch without authentication, and
this repo is private, uses `main`, and keeps its compose under `deploy/` with a `.yml`
extension — four reasons it would fail.

Secrets go in the panel's Environment box. Because GHCR packages inherit repository
visibility and this repo is private, the VPS needs a one-time registry login first:

```bash
echo "$GITHUB_PAT" | docker login ghcr.io -u aashishpahwa --password-stdin
```

A classic PAT with `read:packages` is enough. Making the packages public instead removes
this step but publishes your application images.

`.github/workflows/release.yml` must have run at least once on `main`, or there is nothing
to pull. Check under the repository's Packages tab.

**Route B — SSH.** Clone the repo to the VPS and build there. No registry, no CI
dependency. Steps below.

## Prerequisites

1. **Source on the VPS.** `github.com/aashishpahwa/okom` is private, and the Hostinger
   project API downloads only a compose file — not a repository. So the code has to get
   there another way: a deploy key on the VPS, a PAT, or `scp`. The compose file builds
   from the working tree (`context: ..`), so it expects the repo checked out on the box.
2. **Secrets**, set in the shell that runs `docker compose` (or in a root-owned
   `deploy/.env`, mode `600`). Never commit them.

## Configure

```bash
cd /opt/okom/deploy

export PUBLIC_HOST=your-server.example.com
export PUBLIC_URL=https://your-server.example.com

# Neon: pooled endpoint for the API, direct for the worker.
export DATABASE_URL='postgresql://...-pooler.../neondb?sslmode=require'
export WORKER_DATABASE_URL='postgresql://...(no -pooler).../neondb?sslmode=require'

# Generate once and back it up. Rotating it orphans every stored mailbox credential.
export ENCRYPTION_KEY="$(python3 -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())')"

export BETTER_AUTH_URL=https://ep-orange-haze-a6uuckff.neonauth.us-west-2.aws.neon.tech/neondb/auth
export BETTER_AUTH_JWKS_PATH=/.well-known/jwks.json

export LLM_PROVIDER=openai
export OPENAI_API_KEY='<openai-api-key>'
export TAVILY_API_KEY='<tavily-api-key>'
```

### OpenAI-compatible provider

Set `LLM_PROVIDER=openai_compatible` to use an OpenAI Chat Completions-compatible API.
All four identity and connection values are required. `OPENAI_COMPATIBLE_API_BASE` is the
API root before `/chat/completions`; `OPENAI_COMPATIBLE_PROVIDER` is the stable vendor name
recorded in usage events.

```bash
export LLM_PROVIDER=openai_compatible
export OPENAI_COMPATIBLE_PROVIDER='<provider-name>'
export OPENAI_COMPATIBLE_API_BASE='https://provider.example.invalid/v1'
export OPENAI_COMPATIBLE_API_KEY='<provider-api-key>'
export OPENAI_COMPATIBLE_MODEL='<provider-model-id>'
```

Choose exactly one billing mode. For a paid model, configure both rates in credits per
1,000 tokens (1 credit = $0.01) and leave `OPENAI_COMPATIBLE_FREE_MODEL` false:

```bash
export OPENAI_COMPATIBLE_INPUT_CREDITS_PER_1K='<input-credits-per-1k-tokens>'
export OPENAI_COMPATIBLE_OUTPUT_CREDITS_PER_1K='<output-credits-per-1k-tokens>'
export OPENAI_COMPATIBLE_FREE_MODEL=false
```

For a genuinely free model, leave both rate variables unset and opt in explicitly:

```bash
unset OPENAI_COMPATIBLE_INPUT_CREDITS_PER_1K
unset OPENAI_COMPATIBLE_OUTPUT_CREDITS_PER_1K
export OPENAI_COMPATIBLE_FREE_MODEL=true
```

Missing identity, connection, or pricing values fail before an outbound model request.
Changing provider configuration requires restarting both the API and worker.

The deployed runtime also supports these optional integrations. Leave their variables unset
when the integration is not in use:

```bash
export TOMBA_API_KEY='<tomba-api-key>'
export TOMBA_SECRET='<tomba-secret>'
export EXA_API_KEY='<exa-api-key>'
export REOON_API_KEY='<reoon-api-key>'
```

## Migrate, then start

Migrations do not run on boot — an app container racing another to migrate is how a
half-applied schema happens. Run them once, deliberately:

```bash
python3 scripts/migrate.py "$DATABASE_URL"
```

On the panel route there is no source tree on the box, so run the one-shot `migrate`
service instead — it lives behind a Compose profile precisely so it never runs on `up`:

```bash
docker compose -p okom --profile migrate run --rm migrate
```

```bash
docker compose -p okom up -d --build
```

```bash
docker compose -p okom logs -f api
```

## Two things that are not optional

**Add the origin to Neon Auth.** `trusted_origins` is currently empty with
`allow_localhost: true`, which covers local development only. Sign-up from the deployed
origin fails until `https://your-server.example.com` is added to the Neon Auth
configuration for this project.

**`ENV=production` is enforced, not cosmetic.** `core/config.py` refuses to boot if
`BETTER_AUTH_URL` is unset, and refuses outright if `AUTH_DEV_MODE=true`. The dev-mode
`X-Dev-User` header does not exist in production — sign-up goes through real Better Auth.

## Verify

```bash
curl -fsS https://your-server.example.com/api/health
curl -fsS https://your-server.example.com/.well-known/oauth-protected-resource/mcp
```

The second call proves the agent door is routed: it returns the MCP resource URL and the
three scopes. An unauthenticated `POST https://<host>/mcp` should answer 401 with a
`WWW-Authenticate` header, not the SPA's HTML.

Then open `https://your-server.example.com`, sign up, and walk onboarding → campaign →
approval. The agent steps need the key for the selected LLM adapter plus `TAVILY_API_KEY`;
without them the app runs but those nodes fail.

## Rollback

```bash
docker compose -p okom down
```

Nothing outside the `okom` project and the `okom` network is touched, so this leaves the
other five stacks on the box running.
