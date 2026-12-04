# Okom by Koso

Okom (okom.ai) is a multi-tenant, agent-driven cold outreach platform built by
[Koso](https://koso.ai), currently in closed beta. A user describes the campaign they want
in plain language; an agent designs the whole campaign as an editable flowchart — discovery,
scraping, research, contact finding, human selection, and the email sequence — and a durable
worker executes it.

The campaign is **data, not code**: a versioned DAG of typed nodes drawn from a registry
(`core/nodes/`). Adding a capability means adding a registry entry, not rewriting a prompt.

> Okom began as a rebuild of a single-tenant back-office. That original app is not part of
> this codebase; everything worth keeping was ported, and the original remains in its own
> repository.

## How a campaign works

1. **Onboarding** asks for your website and researches it into a brand profile, which is
   injected into every email the workspace sends (toggleable in Settings).
2. **You describe a campaign** in plain language. The architect agent composes a blueprint
   from the node registry and draws it as a flowchart you can read and correct.
3. **You run it.** The worker walks the graph: discovery, scraping, research, contact
   finding, verification, filtering.
4. **It pauses for you.** A `human_review` node stops the branch and shows the leads it
   found. Only what you select continues.
5. **It sends** from your own mailbox, writing each email at send time from that lead's
   researched fields, respecting daily caps, warmup, your sending window and the
   suppression list.

## Layout

| Path | What |
|---|---|
| `web/` | React + Vite + TS + Tailwind frontend |
| `api/` | FastAPI — HTTP API, SSE agent chat, OAuth callbacks, webhooks |
| `worker/` | Queue consumer — executes campaign nodes and the send scheduler |
| `core/` | Shared Python package (nodes, agents, providers, billing, mail) |
| `db/migrations/` | SQL schema, multi-tenant from row zero |

## Architecture in one paragraph

LangGraph runs the bounded reasoning loops — the campaign architect, the site/lead researcher,
the email writer, the reply classifier. It is deliberately **not** the campaign engine: a
campaign that waits nine days before a follow-up belongs in a durable queue, not an in-process
agent runtime. So campaigns execute on a Postgres-backed job queue (`SELECT … FOR UPDATE SKIP
LOCKED`), where a multi-week delay is just a `run_at` timestamp.

## Stack

**Neon** (serverless Postgres) for data, **Better Auth** (managed by Neon) for identity,
**FastAPI** for the API, a Postgres-backed worker for campaign execution, and **React +
Vite** for the frontend.

Identity is mirrored into our own `app_users` table rather than foreign-keyed into Better
Auth's tables, so an auth-library upgrade cannot break our schema and swapping providers
later is a change to one function. See `db/migrations/20260815000050_identity.sql`.

## Local development

Requires Python 3.11+, Node 24.15+ (24.x), and PostgreSQL 16 (or Docker). Local development runs
against a plain local Postgres; the migrations are identical to what Neon runs.

```bash
make setup        # python venv + deps, npm install
make db           # start postgres, create db, apply migrations
make test         # pytest (integration tests run against real postgres)
make api          # FastAPI on :8000
make worker       # queue worker
make web          # Vite dev server on :5173
```

Against a hosted Neon database where the Postgres port is not reachable (locked-down CI, a
serverless build step), apply migrations over HTTPS instead:

```bash
python scripts/migrate_http.py "$DATABASE_URL"
```

Both runners read the same files in the same order and share the same checksum guard, so a
migration edited after it was applied fails loudly rather than letting environments drift.

Copy `.env.example` to `.env` first. See that file for what each key does and which are
required to boot versus required for a given feature.

On Windows, or against the hosted Neon project rather than a local cluster, see
[`docs/RUNNING.md`](docs/RUNNING.md) — `make` is not available there and the targets above
have direct equivalents.

## Testing

Integration tests run against a real PostgreSQL database, not mocks — the two things most
worth testing here (concurrent job claiming and atomic credit debits) are exactly the things
mocks cannot verify. `make db-test` provisions the test database.

Note that with `TEST_DATABASE_URL` unset every integration test **skips** rather than fails,
so read the skip count before treating a run as green. On Neon, branch the database instead
of provisioning `outreach_test`; the `clean_db` fixture truncates every application table, so
never point the suite at a branch whose data you want to keep.
[`docs/RUNNING.md`](docs/RUNNING.md) covers the three testing tiers in full.

## Credits

Okom was built by [Aashish Pahwa](https://github.com/aashishpahwa) and
[Vedant Shinde](https://github.com/vedant-systems) at [Koso](https://koso.ai).
The history before this public repository was squashed; Vedant wrote a large share of it.
