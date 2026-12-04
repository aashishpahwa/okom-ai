"""Process configuration, read once from the environment."""

from __future__ import annotations

from functools import lru_cache

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    env: str = Field(default="development")

    # Neon in every deployed environment; a local postgres for tests. Neon's pooled
    # endpoint (-pooler) is the right one for the API; the worker holds long transactions
    # and should use the direct endpoint.
    database_url: str = Field(default="postgresql://postgres:postgres@localhost:5432/outreach")
    db_pool_min: int = 2
    db_pool_max: int = 10

    # Mailbox credentials at rest. Absent in dev until the first mailbox is connected.
    encryption_key: str = ""

    # Better Auth (managed by Neon). The API verifies its JWTs against the published
    # JWKS rather than calling the auth service on every request.
    better_auth_url: str = ""
    # Neon Auth publishes its key set here. A self-hosted Better Auth uses /api/auth/jwks.
    better_auth_jwks_path: str = "/.well-known/jwks.json"
    better_auth_issuer: str = ""
    better_auth_audience: str = ""
    jwks_cache_seconds: int = 3600

    # Trusts an X-Dev-User header instead of verifying a JWT. Refuses to activate in
    # production (see the validator below) so it cannot be turned on by a stray env var.
    auth_dev_mode: bool = False

    # Which vendor `core.providers.llm.default_llm()` builds. Switching is a restart rather
    # than a code change. The compatible option is deliberately fully explicit: an operator
    # must identify the upstream, model, endpoint, and how that model should be billed.
    llm_provider: str = "openai"

    anthropic_api_key: str = ""
    openai_api_key: str = ""
    openai_compatible_provider: str = ""
    openai_compatible_api_base: str = ""
    openai_compatible_api_key: str = ""
    openai_compatible_model: str = ""
    # Credits per 1,000 tokens, in the same unit as `billing.pricing` -- one credit is
    # $0.0001, so a $0.20/1M-token model priced at the platform's 3x margin is 6.0 here.
    # `pricing.credits_per_1k_tokens(usd_per_1m)` computes it. Setting these on the old
    # $0.01 credit scale now under-bills by 100x, so re-derive rather than carry a value
    # over from an existing deployment.
    openai_compatible_input_credits_per_1k: float | None = None
    openai_compatible_output_credits_per_1k: float | None = None
    openai_compatible_free_model: bool = False
    email_draft_max_tokens: int = Field(default=4096, ge=512)
    tavily_api_key: str = ""
    reoon_api_key: str = ""
    # Optional vendors. Each is inert until its key is set: the provider is never
    # constructed, and the node that uses it falls back or stays unavailable.
    tomba_api_key: str = ""
    tomba_secret: str = ""
    exa_api_key: str = ""
    apollo_api_key: str = ""

    # Free search for the decision-maker directory (docs/DIRECTORY.md). LangSearch's web
    # search API has no paid tier; a SearXNG instance (the pilot box runs one) answers
    # `/search?format=json` when its settings enable the JSON format. With both unset the
    # directory falls back to Tavily only when `directory_allow_paid_search` is on.
    langsearch_api_key: str = ""
    searxng_url: str = ""
    # Companies House public data API, free with a key. Officers of every UK company.
    companies_house_api_key: str = ""

    # The always-on builder (worker tick `directory.build`). Off means the directory is
    # only written by campaigns; on means the worker keeps discovering companies for the
    # targets in `directory_targets`, finding their leaders, and re-checking addresses.
    directory_enabled: bool = True
    directory_tick_seconds: int = 300
    # Whether the builder may spend money: a model call to read a team page a heuristic
    # could not, or a paid search when no free one is configured. Both default off, so a
    # bare deployment runs the directory at zero vendor cost.
    directory_use_model: bool = False
    directory_allow_paid_search: bool = False
    # How much one tick does. Small on purpose: the tick runs every few minutes forever.
    directory_organisations_per_tick: int = 8
    directory_rechecks_per_tick: int = 40

    # $10 at 1 credit = $0.0001 (see `billing.pricing.CREDIT_USD`). Since a workspace is
    # charged per delivered contact rather than per vendor call, this is about 50 contacts
    # at the current result price -- roughly one real campaign, which is what the Free plan
    # promises. Size it against `RESULT_PRICES`, not against what a campaign costs to run:
    # vendor cost no longer draws on this balance at all.
    signup_credit_grant: int = 500_000
    credit_floor: int = 0

    # Vendor work does not debit the customer -- they are charged for results (see
    # `billing.pricing.RESULT_PRICES`). That removes the balance as the brake on a campaign
    # that consumes vendor calls and delivers nothing, so these two put it back.
    #
    # A campaign may cost this much before it has delivered anything, which has to cover
    # discovery and research for a first batch of leads: at current prices about a hundred
    # researched leads. After that, cost may exceed what the campaign has earned only by
    # `campaign_cost_ceiling_multiple`. 0 on either turns that half of the guard off.
    campaign_cost_grace_credits: int = 50_000
    campaign_cost_ceiling_multiple: float = 3.0

    # How many leads a node works on at once. A node's per-lead work is almost entirely
    # waiting -- a search, a page fetch, a model call -- and doing that one lead at a time
    # is what makes a step take minutes: eighty-seven companies at six seconds each is
    # nine minutes of a run spent idle. Raise it and a step finishes proportionally
    # sooner; raise it too far and the vendors answer 429 instead. It multiplies with
    # `worker_concurrency`, so a worker can have that many nodes each this wide; the leads
    # hold a connection only for the query itself, and asyncpg queues rather than fails
    # when they collide. 1 restores the old strictly sequential behaviour.
    node_lead_concurrency: int = 6

    # Closed beta. When on, creating a workspace needs a redeemed invite code (see
    # core/repositories/beta.py). Off by default so a bare checkout and the test suite
    # behave as an open product; production sets it on.
    beta_gate_enabled: bool = False

    # Comma-separated addresses that operate the beta list. Applied on sign-in, and only
    # ever upwards: being listed grants the flag, being absent never takes it away, so a
    # grant made in the product survives someone tidying this variable. `app_users.is_admin`
    # remains the authority every request is checked against; this is the bootstrap, because
    # otherwise the first operator needs a shell on the box the API runs on.
    admin_emails: str = ""
    # Every workspace an operator owns receives this many credits once per UTC day, from
    # the worker's credits.admin_daily tick (core/repositories/admins.py). Operators run
    # real campaigns to test the product and should never be stopped by the balance.
    # 0 turns the allowance off.
    admin_daily_credits: int = 1_000_000

    # Transactional mail (an invite code, nothing else yet) goes out through Brevo's HTTP
    # API from the worker. No key means nothing is sent and the job records that, so a bare
    # checkout mints codes without needing an account. `mail_from_email` must be a sender
    # Brevo has verified, and the domain should be authenticated there (DKIM, DMARC) or the
    # invite lands in spam, which for a closed beta is the same as not sending it.
    brevo_api_key: str = ""
    mail_from_email: str = "hello@okom.ai"
    mail_from_name: str = "Okom"

    worker_concurrency: int = 4
    worker_poll_interval_seconds: float = 2.0
    worker_claim_ttl_seconds: int = 300

    cors_origins: str = "http://localhost:5173"

    # Agent access (the MCP server at /mcp and the OAuth endpoints under /oauth).
    # `public_url` is the origin the API is reachable at without the /api prefix, which is
    # also the OAuth issuer; `public_web_url` is where the SPA lives, for the consent page.
    # Both default to the local dev layout. `mcp_allowed_hosts` is the Host allow-list the
    # transport enforces against DNS rebinding; empty disables the check, which is only
    # acceptable on a developer machine.
    public_url: str = "http://localhost:8000"
    public_web_url: str = ""
    mcp_allowed_hosts: str = ""

    @field_validator(
        "openai_compatible_input_credits_per_1k",
        "openai_compatible_output_credits_per_1k",
        mode="before",
    )
    @classmethod
    def _empty_optional_number_is_none(cls, value: object) -> object | None:
        """Treat an empty environment variable like an omitted optional number."""
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @property
    def is_production(self) -> bool:
        return self.env.lower() in {"production", "prod"}

    @property
    def jwks_url(self) -> str:
        base = self.better_auth_url.rstrip("/")
        return f"{base}{self.better_auth_jwks_path}" if base else ""

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def issuer_url(self) -> str:
        return self.public_url.rstrip("/")

    @property
    def mcp_public_url(self) -> str:
        return f"{self.issuer_url}/mcp"

    @property
    def web_url(self) -> str:
        if self.public_web_url:
            return self.public_web_url.rstrip("/")
        origins = self.cors_origin_list
        return origins[0].rstrip("/") if origins else self.issuer_url

    @property
    def mcp_allowed_host_list(self) -> list[str]:
        return [h.strip() for h in self.mcp_allowed_hosts.split(",") if h.strip()]

    @property
    def admin_email_list(self) -> list[str]:
        return [e.strip().lower() for e in self.admin_emails.split(",") if e.strip()]

    @model_validator(mode="after")
    def _guard_dev_mode(self) -> Settings:
        # A misconfigured deploy that silently accepts an X-Dev-User header would let
        # anyone impersonate any user. Fail to boot instead.
        if self.auth_dev_mode and self.is_production:
            raise ValueError("AUTH_DEV_MODE cannot be enabled when ENV=production")
        # Production with neither real auth nor dev mode would accept nothing at all;
        # failing at boot is clearer than every request returning 401.
        if self.is_production and not self.better_auth_url:
            raise ValueError("BETTER_AUTH_URL is required when ENV=production")
        # A production box whose model cannot be reached is not healthy, however green
        # /health looks. Fail at boot rather than on the first customer's first brief.
        if self.is_production and self.llm_provider == "openai_compatible":
            missing = [
                name.upper()
                for name in (
                    "openai_compatible_provider",
                    "openai_compatible_api_base",
                    "openai_compatible_api_key",
                    "openai_compatible_model",
                )
                if not getattr(self, name)
            ]
            if missing:
                raise ValueError("LLM_PROVIDER=openai_compatible needs " + ", ".join(missing))
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
