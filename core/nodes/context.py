"""What a node handler is given when it runs."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

from core.config import get_settings
from core.providers.base import UsageContext
from core.providers.contacts import ApolloProvider, ContactCascade, TombaProvider
from core.providers.credentials import Credentials, resolve
from core.providers.fetch import HttpFetchProvider
from core.providers.llm import default_llm
from core.providers.search import TavilyProvider
from core.providers.verify import EmailVerifier
from core.providers.websets import ExaWebsetsProvider


@dataclass(slots=True)
class NodeContext:
    workspace_id: str
    campaign_id: str
    run_id: str
    node_id: str
    kind: str
    config: dict[str, Any]
    # Lead ids arriving from upstream nodes. Empty for source nodes.
    input_lead_ids: list[str] = field(default_factory=list)

    # Provider overrides. Left unset in production, where each accessor builds its own
    # client lazily so a handler that never calls an API never opens one. Set in tests to
    # run a handler's real logic against fakes rather than the network.
    llm_provider: Any | None = None
    contact_provider: Any | None = None
    websets_provider: Any | None = None
    search_provider: Any | None = None
    fetch_provider: Any | None = None
    verify_provider: Any | None = None
    wikidata_provider: Any | None = None
    companies_house_provider: Any | None = None
    provider_credentials: Credentials | None = field(default=None, repr=False)
    # Leads are worked on several at a time (`core/nodes/parallel.py`), so the lazy
    # resolve below has more than one caller waiting on it.
    _credentials_lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)

    @property
    def usage(self) -> UsageContext:
        return UsageContext(
            workspace_id=self.workspace_id, campaign_id=self.campaign_id, node_id=self.node_id
        )

    async def credentials(self) -> Credentials:
        if self.provider_credentials is None:
            async with self._credentials_lock:
                if self.provider_credentials is None:
                    self.provider_credentials = await resolve(self.workspace_id)
        return self.provider_credentials

    async def llm(self) -> Any:
        if self.llm_provider is not None:
            return self.llm_provider
        return default_llm((await self.credentials()).key(get_settings().llm_provider.lower()))

    async def search(self) -> Any:
        if self.search_provider is not None:
            return self.search_provider
        return TavilyProvider((await self.credentials()).key("tavily"))

    def fetcher(self) -> Any:
        return self.fetch_provider or HttpFetchProvider()

    def verifier(self) -> Any:
        """The in-house address verifier: DNS and an SMTP conversation, no vendor.

        Identifies itself with the deployment's own host and sender, so a mail server
        that looks up who is asking finds a real domain.
        """
        if self.verify_provider is None:
            from core.repositories import domains as domains_repo

            settings = get_settings()
            host = urlparse(settings.public_url).hostname or "okom.ai"
            self.verify_provider = EmailVerifier(
                helo_host=host,
                mail_from=settings.mail_from_email or f"verify@{host}",
                # What every workspace's sends have taught us about the domain and the
                # address, so a run starts from the record rather than from nothing.
                store=domains_repo.ProfileStore(),
                outcomes=domains_repo.outcome_for,
            )
        return self.verify_provider

    async def contacts(self) -> Any:
        """The configured contact vendor, or None. Optional by design -- callers fall back."""
        if self.contact_provider is not None:
            return self.contact_provider
        keys = await self.credentials()
        vendors = []
        # Customer-owned vendors precede deployment-owned vendors, then Tomba before Apollo.
        for provider in sorted(
            ("tomba", "apollo"), key=lambda p: keys.sources.get(p) != "workspace"
        ):
            if keys.has(provider):
                vendors.append(
                    TombaProvider(*keys.values[provider])
                    if provider == "tomba"
                    else ApolloProvider(keys.key(provider))
                )
        return ContactCascade(vendors) if vendors else None

    async def websets(self) -> Any:
        """The configured Websets provider, or None when EXA_API_KEY is unset."""
        if self.websets_provider is not None:
            return self.websets_provider
        keys = await self.credentials()
        return ExaWebsetsProvider(keys.key("exa")) if keys.has("exa") else None


@dataclass(slots=True)
class NodeResult:
    """What a node produced.

    `lead_ids` is the set handed to downstream nodes — which is how filtering works: a
    filter emits a subset of what it consumed, and nothing downstream ever sees the rest.
    `waiting` halts the branch without failing it, for human_review.
    """

    lead_ids: list[str] = field(default_factory=list)
    stats: dict[str, Any] = field(default_factory=dict)
    waiting: bool = False
