"""`find_decision_makers`: from a company to the people who run it.

Takes organisation leads (a `domain`, a name) and fans each out to person leads: the
founders and C-level officers the directory already knows, or, for a company it has not
met, the ones the OSINT sources can name with evidence. Each person lead carries the
title, the function, the URL and the sentence that named them, and an address when the
mail server or a vendor confirmed one. The directory is written back on every path, so the
next campaign that meets the company pays nothing to learn the same people.

Billing follows `find_contact`: a person with a usable address is a contact the customer
did not have, charged once through `charge_result`'s idempotency, whether the directory
had it already or the run found it.
"""

from __future__ import annotations

from typing import Any

import structlog

from core.config import get_settings
from core.nodes.context import NodeContext, NodeResult
from core.nodes.drops import record_drops
from core.nodes.parallel import map_leads
from core.osint import finder
from core.osint.roles import matches_roles
from core.repositories import directory as directory_repo
from core.repositories import leads as leads_repo

log = structlog.get_logger(__name__)


async def _tools(ctx: NodeContext, *, use_vendor: bool, use_model: bool) -> finder.Tools:
    from core.osint.companies_house import CompaniesHouseProvider
    from core.osint.wikidata import WikidataProvider
    from core.providers.search import directory_search

    settings = get_settings()
    keys = await ctx.credentials()
    # A campaign node may use the paid engine it already has, but the free ones go first.
    search = ctx.search_provider or directory_search(allow_paid=True) or await ctx.search()
    return finder.Tools(
        usage=ctx.usage,
        fetcher=ctx.fetcher(),
        verifier=ctx.verifier(),
        search=search,
        llm=(await ctx.llm()) if use_model else None,
        contacts=(await ctx.contacts()) if use_vendor else None,
        wikidata=ctx.wikidata_provider or WikidataProvider(),
        companies_house=(
            ctx.companies_house_provider
            or (
                CompaniesHouseProvider(keys.key("companies_house"))
                if keys.has("companies_house")
                else (
                    CompaniesHouseProvider(settings.companies_house_api_key)
                    if settings.companies_house_api_key
                    else None
                )
            )
        ),
    )


def _person_lead(org: dict[str, Any], person: directory_repo.Person) -> dict[str, Any]:
    fields = person.as_lead_fields()
    key = directory_repo.name_key(person.first_name, person.last_name)
    return {
        "external_key": f"person:{person.domain}:{key}",
        "organisation_name": org.get("organisation_name")
        or org.get("company_name")
        or person.organisation_name,
        "domain": person.domain,
        "url": org.get("url") or f"https://{person.domain}",
        "organisation_lead_id": org["id"],
        **fields,
        "email": person.email,
    }


async def find_decision_makers(ctx: NodeContext) -> NodeResult:
    domain_field = str(ctx.config.get("domain_field") or "domain")
    roles = [str(r) for r in ctx.config.get("roles") or [] if str(r).strip()] or list(
        finder.DEFAULT_ROLES
    )
    max_people = max(1, min(10, int(ctx.config.get("max_people", 3))))
    use_directory = bool(ctx.config.get("use_directory", True))
    find_addresses = bool(ctx.config.get("find_addresses", True))
    use_vendor = bool(ctx.config.get("use_vendor", True))
    use_model = bool(ctx.config.get("use_model", True))
    sources = (
        tuple(
            str(s)
            for s in ctx.config.get("sources") or finder.ALL_SOURCES
            if str(s) in finder.ALL_SOURCES
        )
        or finder.ALL_SOURCES
    )
    fresh_days = int(ctx.config.get("fresh_days", directory_repo.PERSON_FRESH.days))
    from datetime import timedelta

    fresh = timedelta(days=max(1, fresh_days))
    tools = await _tools(ctx, use_vendor=use_vendor, use_model=use_model)

    async def people_for(lead: dict[str, Any]) -> tuple[list[dict[str, Any]], str, str]:
        """This company's person leads, where they came from, and a drop reason when none."""
        values = leads_repo.flatten(lead)
        domain = str(values.get(domain_field) or "").strip().lower()
        if not domain:
            return [], "", "missing_domain"
        company = str(
            values.get("organisation_name")
            or values.get("company_name")
            or values.get("company")
            or ""
        )
        found: list[directory_repo.Person] = []
        route = ""
        if use_directory:
            found = await directory_repo.people_at(
                domain, roles=roles, fresh_within=fresh, limit=max_people
            )
            route = "directory" if found else ""
        if len(found) < max_people:
            org = await directory_repo.get_organisation(domain)
            recently = (
                org is not None
                and org.get("searched_at") is not None
                and org["searched_at"] > _now() - fresh
            )
            if not recently:
                await finder.build_organisation(
                    tools,
                    domain=domain,
                    company=company,
                    roles=roles,
                    sources=sources,
                    use_model=use_model,
                    find_addresses=find_addresses,
                    use_vendor=use_vendor,
                    max_people=max_people,
                    max_addresses=max_people,
                )
                found = await directory_repo.people_at(
                    domain, roles=roles, fresh_within=fresh, limit=max_people
                )
                route = route or ("sources" if found else "")
        if not found:
            return [], "", "no_decision_maker_found"
        people = [p for p in found if matches_roles(p.title, roles)][:max_people]
        if not people:
            return [], "", "no_decision_maker_found"
        # An address is found for a directory hit that lacks one, too: a person the
        # directory knows by name is half a contact.
        if find_addresses:
            for person in people:
                if person.usable_address or person.email_status == "invalid":
                    continue
                from core.mail.patterns import split_name

                first, last = split_name(person.name)
                answer = await finder.find_address(
                    tools, domain, first, last, use_vendor=use_vendor
                )
                if answer is None:
                    continue
                email, status, provenance = answer
                await directory_repo.set_address(
                    person.id,
                    email,
                    status,
                    provenance,
                    source="vendor" if provenance == "vendor" else "pattern",
                )
                person.email, person.email_status, person.email_provenance = (
                    email,
                    status,
                    provenance,
                )
        return [_person_lead(lead, p) for p in people], route, ""

    orgs = await leads_repo.get_many(ctx.input_lead_ids)
    outcomes = await map_leads(orgs, people_for)

    person_leads: list[dict[str, Any]] = []
    drops: list[tuple[str, str, str]] = []
    by_route = {"directory": 0, "sources": 0}
    for org, (people, route, reason) in zip(orgs, outcomes, strict=True):
        if reason:
            drops.append((org["id"], reason, ""))
            continue
        by_route[route] = by_route.get(route, 0) + 1
        person_leads.extend(people)

    ids = await leads_repo.upsert_many(
        ctx.workspace_id, ctx.campaign_id, person_leads, source_node_id=ctx.node_id
    )
    charged = 0
    for lead_id, lead in zip(ids, person_leads, strict=True):
        if lead.get("email") and lead.get("email_status") in ("valid", "probable"):
            from core.nodes.handlers import charge_contact

            await charge_contact(ctx, lead_id)
            charged += 1
    await record_drops(ctx.workspace_id, run_id=ctx.run_id, node_id=ctx.node_id, drops=drops)
    return NodeResult(
        lead_ids=ids,
        stats={
            "organisations": len(orgs),
            "people": len(ids),
            "with_address": charged,
            "from_directory": by_route.get("directory", 0),
            "from_sources": by_route.get("sources", 0),
            "no_people": len(drops),
        },
    )


def _now() -> Any:
    from datetime import UTC, datetime

    return datetime.now(UTC)


__all__ = ["find_decision_makers"]
