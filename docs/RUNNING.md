# Running and testing Okom

How to get this repo running locally, how to verify it actually works, and the handful of
things that will bite you. The `Makefile` targets are the source of truth on macOS/Linux;
this document covers what they do and how to run them on Windows, where `make` is not
available.

## Prerequisites

| Need | Why |
|---|---|
| Python 3.11+ | API, worker, `core/`. Verified working on 3.13. |
| Node 24.15+ (24.x) | `web/` (Vite + React); run `nvm use` inside `web/`. |
| A PostgreSQL 16+ database | Everything. There is no in-memory or mocked mode. |

The database is not optional. Integration tests run against real Postgres by deliberate
design — see the rationale at the top of [`tests/conftest.py`](../tests/conftest.py): the two
properties most worth proving here (concurrent workers never claim the same job, concurrent
debits cannot overdraw a workspace) are properties of Postgres locking. A mock would assert
only that the code calls the functions we wrote, which is the part not in doubt.

If you have no local Postgres, no Docker, and no `make` — the common case on Windows — use
the Neon setup below rather than installing a local cluster.

## Database: the Neon project

Okom targets Neon in production, and the hosted project doubles as the local dev database.

| | |
|---|---|
| Project | `okom` |
| Project ID | `soft-glade-07964444` |
| Region | `aws-us-west-2`, Postgres 18 |
| `main` branch | `br-little-mud-a6gn9dli` — dev data, all migrations applied |
| `test` branch | `br-rough-pond-a6u81qrx` — disposable target for the test suite |

Connection strings carry a role password, so they are not recorded here. Fetch them from
the [Neon console](https://console.neon.tech) or the Neon MCP `get_connection_string` tool,
and put them in `.env` (which is gitignored).

### Pooled vs direct endpoint

The host with `-pooler` in it is the pooled endpoint; the same host without it is direct.
They are not interchangeable:

- **API** → pooled. Many short requests.
- **Worker** → direct. It holds longer transactions, and the pooler's transaction mode does
  not support them well.
- **Test suite** → direct. Same reason: the job-claiming and credit-debit tests hold
  multi-statement transactions and depend on real session semantics.

### Branches instead of a separate test database

On a local cluster, `make db-test` drops and recreates an `outreach_test` database. On Neon
the equivalent is a **branch** — an instant copy-on-write fork that inherits the schema and
migration history, so no migration step is needed after creating one.

> **Hazard.** The `clean_db` fixture `TRUNCATE`s every application table between tests.
> Pointing `TEST_DATABASE_URL` at the `main` branch will wipe your dev data. Always point it
> at a throwaway branch.

## Environment

Copy `.env.example` to `.env` and fill it in. Required just to boot:

- `DATABASE_URL` — pooled endpoint for the API, direct for the worker
- `ENCRYPTION_KEY` — Fernet key encrypting mailbox credentials at rest. Generate with
  `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`.
  **Back it up** — rotating it makes every stored mailbox credential unreadable.
- `ENV=development`

Feature-gated (the app boots without them; the features 402 or fail):

- `LLM_PROVIDER` — `openai` (default, `gpt-5.6-luna`), `anthropic`
  (`claude-sonnet-4-5`), or `openai_compatible`. Only the selected adapter's key is needed.
  `get_settings()` is cached, so changing this needs an API **and** worker restart.
- `OPENAI_API_KEY` **or** `ANTHROPIC_API_KEY`, plus `TAVILY_API_KEY` — the architect agent,
  brand research, the email writer. Metered per workspace as credits (`core/billing`).

For a generic Chat Completions-compatible endpoint, set all of
`OPENAI_COMPATIBLE_PROVIDER`, `OPENAI_COMPATIBLE_API_BASE`,
`OPENAI_COMPATIBLE_API_KEY`, and `OPENAI_COMPATIBLE_MODEL`. The API base is the root before
`/chat/completions`; the provider value is the vendor identity stored in usage records.
Then either set both `OPENAI_COMPATIBLE_INPUT_CREDITS_PER_1K` and
`OPENAI_COMPATIBLE_OUTPUT_CREDITS_PER_1K`, or explicitly set
`OPENAI_COMPATIBLE_FREE_MODEL=true`. Unknown or ambiguously priced LLM models fail before
an outbound request.

Credit mapping is **1 credit = $0.01** in `core/billing/pricing.py`. A provider with no
`PRICES` row still bills **zero** for legacy non-LLM operations. LLM calls are stricter:
built-in models require an exact model-price row, and compatible models require explicit
rates or the explicit free-model flag.

Never paste keys into a chat, a commit, or a shared log. If one is exposed, rotate it at the
vendor rather than relying on it being short-lived.

### Closed beta

`BETA_GATE_ENABLED=true` makes workspace creation require a redeemed invite code. Requests
arrive from the homepage form into `beta_access_requests`. Off by default so a bare checkout
behaves as an open product; the compose files turn it on.

**Seeing what came in.** An operator reads the list at `/admin` in the product: every
request, filterable by status, with one click to mint a code and copy it. When something is
waiting, the top bar carries a periwinkle `N waiting` pill on every screen, so a new request
does not depend on anyone remembering to look. They enter the code at sign-up or on `/invite`.

**How the code reaches them.** Minting a code queues a `beta.invite_email` job in the same
transaction, and the worker sends it through Brevo (`core/mail/transactional.py`,
`worker/handlers/beta_mail.py`): the code, and a sign-up link that fills it in. Set
`BREVO_API_KEY` (Brevo › SMTP & API › API keys) and make `MAIL_FROM_EMAIL` a sender Brevo
has verified, with the domain authenticated there (DKIM, DMARC), or the invite lands in
spam. With no key the job completes as `sent: false` and the console still shows the code
to send by hand. This is the product's own mail; campaigns still leave through the
customer's mailbox.

**Becoming an operator.** Nobody is one by default, including the first user. List the
addresses in `ADMIN_EMAILS` and each is granted the flag when it next signs in:

```
ADMIN_EMAILS=you@example.com,teammate@example.com
```

It only ever grants. Dropping an address does not take the flag away, because a grant made
in the product should not evaporate when someone tidies an environment variable; revoke with
`scripts/admin.py revoke`. Sign-up is open, so this hands the console to whoever holds the
address: list ones that already have an account.

**What an operator gets.** Every workspace an operator owns receives `ADMIN_DAILY_CREDITS`
(10,000 by default) once per UTC day, from the worker's hourly `credits.admin_daily` tick,
so testing on real campaigns never stops at the balance. Only owned workspaces are funded:
an operator invited into a customer's workspace does not fund it. `scripts/admin.py grant`
applies today's allowance immediately; `ADMIN_EMAILS` grants land at the next tick, within
the hour. Set `ADMIN_DAILY_CREDITS=0` to turn it off. The CLI remains the path for a box with a
shell and no restart to spare:

```powershell
.venv\Scripts\python scripts/admin.py grant someone@company.com
.venv\Scripts\python scripts/beta_invite.py list pending
.venv\Scripts\python scripts/beta_invite.py invite someone@company.com
```

`scripts/admin.py` needs the address to have signed in once already, since `app_users` is
populated on login.

### Better Auth (Neon Auth)

Already provisioned on this project — email/password sign-up is enabled and localhost is a
trusted origin, so the browser flow works without extra setup.

```
BETTER_AUTH_URL=https://ep-orange-haze-a6uuckff.neonauth.us-west-2.aws.neon.tech/neondb/auth
BETTER_AUTH_JWKS_PATH=/.well-known/jwks.json
VITE_BETTER_AUTH_URL=https://ep-orange-haze-a6uuckff.neonauth.us-west-2.aws.neon.tech/neondb/auth
VITE_API_URL=http://localhost:8000
```

> **`.env.example` ships the wrong JWKS path.** Its default is `/api/auth/jwks`, but Neon
> publishes ours at `/.well-known/jwks.json`. The API builds the JWKS URL by concatenating
> `BETTER_AUTH_URL + BETTER_AUTH_JWKS_PATH`, so the default silently fails token
> verification. Override it as shown above.

## Setup

macOS/Linux:

```bash
make setup
```

Windows (PowerShell) — `make` is unavailable, so run the equivalents directly:

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -e ".[agents,dev]"
cd web; npm install; cd ..
```

## Migrations

Both runners read the same files in the same order and share a checksum guard, so a
migration edited after it was applied fails loudly rather than letting environments drift.

```powershell
# Over the Postgres wire protocol (port 5432 reachable)
.venv\Scripts\python scripts/migrate.py "$env:DATABASE_URL"

# Over HTTPS — for locked-down CI, serverless build steps, or any host where 5432 is blocked
.venv\Scripts\python scripts/migrate_http.py "$env:DATABASE_URL"
```

Migrations are written to re-run safely; CI proves it by deleting `schema_migrations` and
re-applying the whole set.

## Running the app

| Target | macOS/Linux | Windows |
|---|---|---|
| API on :8000 | `make api` | `.venv\Scripts\uvicorn api.main:app --reload --port 8000` |
| Worker | `make worker` | `.venv\Scripts\python -m worker` |
| Web on :5173 | `make web` | `cd web; npm run dev` |
| Lint | `make lint` | `.venv\Scripts\ruff check core api worker tests scripts` |
| Typecheck | `make typecheck` | `.venv\Scripts\mypy core api worker` |

## Testing, in three tiers

### Tier 1 — the integration suite

The real signal. Twelve test files covering the queue, credits, tenancy, node execution,
sending, blueprints, and the email writer. No API keys needed.

```powershell
$env:TEST_DATABASE_URL = "postgresql://...<direct endpoint>.../neondb?sslmode=require"
.venv\Scripts\python -m pytest -q
```

> **Without `TEST_DATABASE_URL` set, every integration test silently skips** — see the
> `requires_db` marker in `tests/conftest.py`. A green run that reports mostly skips has
> tested nothing. Read the skip count, not just the colour.

Against a remote Neon branch the suite is slow: each test truncates ~25 tables over a WAN
round trip. A local cluster is markedly faster if you run it often.

### Tier 2 — drive the API by hand

`AUTH_DEV_MODE=true` swaps JWT verification for a trusted `X-Dev-User` header, so you can
exercise routing, tenancy, and onboarding without standing up auth. The app **refuses to
start** with this enabled when `ENV=production` (`core/config.py`).

```powershell
$env:AUTH_DEV_MODE = "true"; $env:ENV = "development"
.venv\Scripts\uvicorn api.main:app --reload --port 8000
```

Then open `http://localhost:8000/docs` and send a header like `X-Dev-User: alice`. Any
handle works; it is upserted through the same `sync_auth_user` path a real login uses.

### Tier 3 — the full browser flow

Run the API, worker, and web dev server together, then sign up through Better Auth at
`http://localhost:5173`. Note that the frontend has **no dev-mode bypass** — `web/src/lib/api.ts`
only ever sends a Better Auth bearer token, so `AUTH_DEV_MODE` does nothing for the browser
path. Tier 3 needs the real `BETTER_AUTH_URL` wired up.

End-to-end path worth walking: onboarding (website → brand profile) → describe a campaign →
architect renders a blueprint flowchart → run it → `human_review` pauses the branch → select
leads → send. The agent steps need `ANTHROPIC_API_KEY` and `TAVILY_API_KEY`.

## Gotchas, collected

- `make` is not available on Windows, and the `Makefile` assumes POSIX venv layout
  (`.venv/bin`, not `.venv/Scripts`) plus `psql`/`pg_ctlcluster`. Use the tables above.
- `TEST_DATABASE_URL` unset ⇒ silent skips, not failures.
- Never point `TEST_DATABASE_URL` at a branch whose data you want to keep.
- `.env.example`'s `BETTER_AUTH_JWKS_PATH` default does not match this Neon project.
- Use the direct (non-pooled) endpoint for the worker and the test suite.
- Rotating `ENCRYPTION_KEY` orphans every stored mailbox credential.
