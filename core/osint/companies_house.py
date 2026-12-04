"""Officers of UK companies, from Companies House.

The public register lists every active officer of every UK company with the occupation
they gave, which for a small company is usually the founders and the managing director.
It is free with an API key (`COMPANIES_HOUSE_API_KEY`), rate-limited to 600 requests per
five minutes, and, being a statutory register, is the one source here that is complete
for its country. It says "director" far more often than it says "CEO", so
`merge_sightings` lets a team page's title outrank it.

Without a key the provider is never constructed and the finder simply skips this source.
"""

from __future__ import annotations

import base64
from typing import Any

from core.nodes.company_discovery import names_company
from core.osint.people import Sighting
from core.osint.roles import classify_title
from core.providers.base import Provider, UsageContext

API = "https://api.company-information.service.gov.uk"

# Roles worth recording; secretaries and nominees are not decision-makers.
OFFICER_ROLES = {"director", "llp-member", "llp-designated-member", "member", "general-partner"}


class CompaniesHouseProvider(Provider):
    name = "companies_house"

    def _headers(self) -> dict[str, str]:
        token = base64.b64encode(f"{self._require_key()}:".encode()).decode()
        return {"Authorization": f"Basic {token}", "Accept": "application/json"}

    async def find_company(self, ctx: UsageContext, company: str) -> dict[str, Any] | None:
        """The register entry for this company, or None when the top hits do not name it."""
        payload = await self._request(
            "GET",
            f"{API}/search/companies",
            headers=self._headers(),
            params={"q": company, "items_per_page": 5},
        )
        await self._meter(ctx, "lookup", 1, metadata={"company": company[:100]})
        for item in payload.get("items") or []:
            if not isinstance(item, dict):
                continue
            title = str(item.get("title") or "")
            if item.get("company_status") not in (None, "active"):
                continue
            if names_company(title, company) and item.get("company_number"):
                return {"number": str(item["company_number"]), "title": title}
        return None

    async def officers(self, ctx: UsageContext, number: str) -> list[Sighting]:
        payload = await self._request(
            "GET",
            f"{API}/company/{number}/officers",
            headers=self._headers(),
            params={"items_per_page": 50},
        )
        await self._meter(ctx, "lookup", 1, metadata={"company_number": number})
        return parse_officers(payload, number)

    async def people(self, ctx: UsageContext, company: str) -> tuple[str, list[Sighting]]:
        found = await self.find_company(ctx, company)
        if found is None:
            return "", []
        return found["number"], await self.officers(ctx, found["number"])


def parse_officers(payload: dict[str, Any], number: str) -> list[Sighting]:
    """Active officers as sightings. Names arrive as "SHARMA, Priya Anjali"."""
    sightings: list[Sighting] = []
    for item in payload.get("items") or []:
        if not isinstance(item, dict) or item.get("resigned_on"):
            continue
        role = str(item.get("officer_role") or "")
        if role not in OFFICER_ROLES:
            continue
        surname, _, forenames = str(item.get("name") or "").partition(",")
        first = forenames.strip().split()[0] if forenames.strip() else ""
        last = " ".join(w.capitalize() for w in surname.strip().split())
        if not first or not last:
            continue
        occupation = str(item.get("occupation") or "").strip()
        # "Company Director" and "Director" say nothing a register row did not; a real
        # occupation ("Chief Executive Officer", "Managing Director") is kept as the title.
        title = (
            occupation
            if classify_title(occupation).function not in ("other", "director")
            else "Director"
        )
        sightings.append(
            Sighting(
                first_name=first.capitalize(),
                last_name=last,
                title=title,
                source="companies_house",
                url=f"https://find-and-update.company-information.service.gov.uk/company/{number}/officers",
                quote="",
            )
        )
    return sightings


__all__ = ["CompaniesHouseProvider", "OFFICER_ROLES", "parse_officers"]
