"""Contact-finding vendors.

Optional by design. The `find_contact` node scrapes published addresses first, which
handles most link-building targets for free; a vendor here is the fallback for sites that
publish nothing. With no key configured the provider is simply never constructed, and the
node keeps its scrape-then-LLM behaviour.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from core.config import get_settings
from core.errors import ProviderError
from core.providers.base import Provider, UsageContext

TOMBA_API = "https://api.tomba.io/v1"


@dataclass(slots=True)
class Contact:
    email: str
    first_name: str = ""
    last_name: str = ""
    position: str = ""
    # 0-100 where the vendor supplies one. Used to prefer a confident match over a guess.
    score: int = 0
    source: str = ""
    # The vendor's own verdict on the address, in Okom's vocabulary (`valid`, `probable`,
    # `invalid`, `risky`) or "" when the vendor offered none. A vendor that has already
    # checked an address saves the verifier a conversation with the mail server.
    verification: str = ""

    @property
    def full_name(self) -> str:
        return f"{self.first_name} {self.last_name}".strip()


class TombaProvider(Provider):
    """Tomba domain search and email finder.

    Two headers rather than one: Tomba splits the credential into a public key and a
    secret, and sends both on every request.

    Responses are read defensively. Vendors reshape payloads without warning, and a
    KeyError deep inside a campaign node is a worse failure than returning nothing and
    letting the lead continue unenriched.
    """

    name = "tomba"

    def __init__(self, api_key: str = "", secret: str = "") -> None:
        settings = get_settings()
        super().__init__(api_key or settings.tomba_api_key)
        self.secret = secret or settings.tomba_secret

    def _headers(self) -> dict[str, str]:
        key = self._require_key()
        if not self.secret:
            raise ProviderError(
                self.name,
                "TOMBA_SECRET is not set. Tomba needs both a key and a secret.",
                retryable=False,
            )
        return {"X-Tomba-Key": key, "X-Tomba-Secret": self.secret, "accept": "application/json"}

    @staticmethod
    def _to_contact(row: dict[str, Any]) -> Contact | None:
        email = str(row.get("email") or "").strip().lower()
        if not email or "@" not in email:
            return None
        sources = row.get("sources") or []
        source = ""
        if isinstance(sources, list) and sources:
            first = sources[0]
            source = (
                str(first.get("uri") or first.get("website_url") or "")
                if isinstance(first, dict)
                else str(first)
            )
        try:
            score = int(row.get("score") or 0)
        except (TypeError, ValueError):
            score = 0
        verification = row.get("verification") or {}
        return Contact(
            email=email,
            first_name=str(row.get("first_name") or ""),
            last_name=str(row.get("last_name") or ""),
            position=str(row.get("position") or row.get("department") or ""),
            score=score,
            source=source,
            verification=tomba_status(
                str(verification.get("status") or "") if isinstance(verification, dict) else ""
            ),
        )

    async def domain_search(
        self, ctx: UsageContext, domain: str, *, limit: int = 10
    ) -> list[Contact]:
        """Every address the vendor knows for a domain, best score first."""
        payload = await self._request(
            "GET",
            f"{TOMBA_API}/domain-search",
            headers=self._headers(),
            params={"domain": domain, "limit": limit},
        )
        await self._meter(ctx, "search", 1, metadata={"domain": domain})

        data = payload.get("data") or {}
        rows = data.get("emails") if isinstance(data, dict) else None
        contacts = [c for c in (self._to_contact(r) for r in rows or []) if c]
        return sorted(contacts, key=lambda c: -c.score)

    async def email_finder(
        self, ctx: UsageContext, domain: str, first_name: str, last_name: str
    ) -> Contact | None:
        """The address for one named person, when you already know who to reach."""
        payload = await self._request(
            "GET",
            f"{TOMBA_API}/email-finder",
            headers=self._headers(),
            params={"domain": domain, "first_name": first_name, "last_name": last_name},
        )
        await self._meter(ctx, "find", 1, metadata={"domain": domain})

        data = payload.get("data") or {}
        return self._to_contact(data) if isinstance(data, dict) else None

    async def verify(self, ctx: UsageContext, email: str) -> str:
        """Tomba's verdict on one address: valid, probable, risky, invalid or unverified.

        `result` is the vendor's deliverability call and `status` its reason. An accept-all
        domain comes back `probable`, matching the in-house verifier: the server there says
        yes to everything, so its yes to this address is not evidence.
        """
        payload = await self._request(
            "GET",
            f"{TOMBA_API}/email-verifier/{email}",
            headers=self._headers(),
        )
        await self._meter(ctx, "verify", 1, metadata={"domain": email.rsplit("@", 1)[-1]})

        data = payload.get("data") or {}
        row = data.get("email") if isinstance(data, dict) else None
        if not isinstance(row, dict):
            return "unverified"
        return tomba_status(str(row.get("status") or ""), str(row.get("result") or ""))


def tomba_status(status: str, result: str = "") -> str:
    """Map Tomba's `status`/`result` pair onto Okom's address vocabulary."""
    status, result = status.lower().strip(), result.lower().strip()
    if result == "undeliverable" or status in {"invalid", "disposable"}:
        return "invalid"
    if status == "accept_all":
        return "probable"
    if result == "deliverable" or status in {"valid", "webmail"}:
        return "valid"
    if result == "risky":
        return "risky"
    return "unverified" if status or result else ""


def default_contact_finder() -> TombaProvider | None:
    """The configured finder, or None when no vendor is set up.

    Returning None rather than raising is what makes the vendor optional: the node checks
    for one and falls back to its own scraping when there is none.
    """
    settings = get_settings()
    if settings.tomba_api_key and settings.tomba_secret:
        return TombaProvider()
    return None


class ApolloProvider(Provider):
    """Search IDs, then enrich: Apollo search deliberately does not expose emails."""

    name = "apollo"

    async def domain_search(
        self, ctx: UsageContext, domain: str, *, limit: int = 10
    ) -> list[Contact]:
        headers = {"x-api-key": self._require_key(), "accept": "application/json"}
        limit = max(1, min(10, limit))
        payload = await self._request(
            "POST",
            "https://api.apollo.io/api/v1/mixed_people/api_search",
            headers=headers,
            json_body={"q_organization_domains_list": [domain], "per_page": limit, "page": 1},
        )
        await self._meter(ctx, "search", 1)
        details = [
            {"id": p["id"]}
            for p in payload.get("people", [])
            if isinstance(p, dict) and p.get("id")
        ][:limit]
        if not details:
            return []
        payload = await self._request(
            "POST",
            "https://api.apollo.io/api/v1/people/bulk_match",
            headers=headers,
            json_body={
                "details": details,
                "reveal_personal_emails": False,
                "reveal_phone_number": False,
            },
        )
        await self._meter(ctx, "enrich", len(details))
        found = []
        for row in payload.get("matches") or []:
            if not isinstance(row, dict):
                continue
            email = str(row.get("email") or "").strip().lower()
            # Domain filtering may include previous employers. Never return their new address.
            if "@" not in email or email.rsplit("@", 1)[1] != domain.lower():
                continue
            found.append(
                Contact(
                    email=email,
                    first_name=str(row.get("first_name") or ""),
                    last_name=str(row.get("last_name") or ""),
                    position=str(row.get("title") or ""),
                    source="apollo",
                    score=100 if row.get("email_status") == "verified" else 0,
                )
            )
        return found


class ContactCascade:
    """Try configured vendors in order; unavailable subscriptions do not kill scraping."""

    def __init__(self, vendors: list[Provider]) -> None:
        self.vendors = vendors

    async def domain_search(
        self, ctx: UsageContext, domain: str, *, limit: int = 10
    ) -> list[Contact]:
        for vendor in self.vendors:
            try:
                contacts = await vendor.domain_search(ctx, domain, limit=limit)
            except ProviderError:
                continue
            if contacts:
                for contact in contacts:
                    if not contact.source:
                        contact.source = vendor.name
                return contacts
        return []
