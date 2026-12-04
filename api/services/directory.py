"""The directory as a workspace sees it: who runs a company, looked up by domain.

One door for the router and the MCP tool. A workspace may ask about a company; it may
not list the directory by industry, because that is a mailing list and no tenant was
promised one. Exports are the operator's (`scripts/directory.py export`).
"""

from __future__ import annotations

from typing import Any

from core.errors import ValidationError
from core.nodes.handlers import organisation_domain
from core.repositories import directory as directory_repo


def _view(person: directory_repo.Person) -> dict[str, Any]:
    return {
        "id": person.id,
        "domain": person.domain,
        "name": person.name,
        "first_name": person.first_name,
        "last_name": person.last_name,
        "title": person.title,
        "function": person.function,
        "seniority": person.seniority,
        # The address itself is handed over by a campaign step, which is what charges
        # for it. A lookup says whether one is known and how good it is.
        "has_address": bool(person.email) and person.email_status not in ("", "invalid"),
        "email_status": person.email_status,
        "evidence_url": person.evidence_url,
        "evidence_quote": person.evidence_quote,
        "evidence_source": person.evidence_source,
        "last_seen_at": person.last_seen_at.isoformat() if person.last_seen_at else None,
    }


async def people_at(
    domain: str, *, roles: list[str] | None = None, limit: int = 10
) -> dict[str, Any]:
    clean = organisation_domain(domain)
    if not clean:
        raise ValidationError("domain must be a public hostname such as acme.com.")
    org = await directory_repo.get_organisation(clean)
    people = await directory_repo.people_at(
        clean, roles=roles or (), fresh_within=None, limit=max(1, min(limit, 25))
    )
    return {
        "domain": clean,
        "organisation": {
            "name": (org or {}).get("name") or "",
            "industries": list((org or {}).get("industries") or []),
            "searched_at": (
                org["searched_at"].isoformat() if org and org.get("searched_at") else None
            ),
        }
        if org
        else None,
        "people": [_view(p) for p in people],
    }


__all__ = ["people_at"]
