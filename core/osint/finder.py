"""Building one company's entry in the directory: who runs it, and how to reach them.

`build_organisation` is the whole procedure, and both callers use it: the
`find_decision_makers` node when a campaign meets a company the directory has not seen,
and the worker's `directory.build` tick for every company queued by an operator or found
under a target. The order of sources is the order they pay off per call, and the free
ones come first:

1. the company's own leadership page, read without a model (`people_from_text`,
   `people_from_json_ld`), and with one only when the heuristic found nobody and the
   caller allows the spend;
2. Wikidata, for the companies large enough to have an item;
3. Companies House, for UK companies, when a key is configured;
4. a web search for the company and the roles: profile titles read directly, snippets
   and press releases through a model when allowed.

Then, for the most senior people without an address: the mail server (`find_pattern`,
free), and the contact vendor's finder when one is configured and allowed. Every sighting
and every address is written to the directory as it is found, so a run that dies half way
still left what it learned.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import structlog

from core.errors import ProviderError
from core.mail.patterns import split_name
from core.osint.people import (
    Merged,
    Sighting,
    leadership_urls,
    merge_sightings,
    people_from_json_ld,
    people_from_page,
    people_from_search,
    people_from_text,
)
from core.osint.roles import DECISION_MAKER_FUNCTIONS, matches_roles
from core.providers.base import UsageContext
from core.repositories import directory as directory_repo

log = structlog.get_logger(__name__)

ALL_SOURCES = ("team_page", "wikidata", "companies_house", "search", "press")
DEFAULT_ROLES = ["CEO", "Founder", "CTO", "CFO", "COO", "CMO"]
# Leadership pages tried per company before giving up on the site.
MAX_LEADERSHIP_PAGES = 4


@dataclass(slots=True)
class Tools:
    """What the finder is given. Any of the optional ones may be None, and the source that
    needs it is skipped: no search engine means no search source, no model means no page
    is read by a model, no vendor means no vendor lookup."""

    usage: UsageContext
    fetcher: Any
    verifier: Any
    search: Any | None = None
    llm: Any | None = None
    contacts: Any | None = None
    wikidata: Any | None = None
    companies_house: Any | None = None


@dataclass(slots=True)
class FoundPerson:
    person_id: str
    first_name: str
    last_name: str
    title: str
    source: str
    url: str
    quote: str
    email: str = ""
    email_status: str = ""
    email_provenance: str = ""

    @property
    def name(self) -> str:
        return f"{self.first_name} {self.last_name}".strip()


@dataclass(slots=True)
class Built:
    domain: str
    people: list[FoundPerson] = field(default_factory=list)
    leadership_url: str = ""
    wikidata_id: str = ""
    company_number: str = ""
    sources_used: list[str] = field(default_factory=list)
    addresses_found: int = 0
    # Non-fatal trouble on the way: the site could not be fetched, a source would not
    # answer, the mail server raised. A build with people and problems is still a build;
    # one with problems and nobody is what the tick reports as a failure.
    problems: list[str] = field(default_factory=list)

    @property
    def reachable(self) -> bool:
        return not any(p.startswith("site unreachable") for p in self.problems)


async def _leadership_pages(
    tools: Tools, domain: str, known_url: str = ""
) -> tuple[list[Any], str]:
    """Pages of the site that have text, and why none could be read when none could."""
    pages: list[Any] = []
    candidates = [known_url] if known_url else []
    links: list[str] = []
    last_error = ""
    try:
        home = await tools.fetcher.fetch(tools.usage, f"https://{domain}")
        links = list(home.links or [])
        if home.status < 400 and home.text.strip():
            pages.append(home)
    except ProviderError as exc:
        last_error = str(exc)
    candidates += [u for u in leadership_urls(domain, links) if u != known_url]
    for url in candidates[:MAX_LEADERSHIP_PAGES]:
        try:
            page = await tools.fetcher.fetch(tools.usage, url)
        except ProviderError as exc:
            last_error = last_error or str(exc)
            continue
        if page.status >= 400 or not page.text.strip():
            continue
        pages.append(page)
    return pages, ("" if pages else f"site unreachable: {last_error or 'no page had text'}")


async def find_people(
    tools: Tools,
    *,
    domain: str,
    company: str,
    roles: list[str] | None = None,
    sources: tuple[str, ...] = ALL_SOURCES,
    known_leadership_url: str = "",
    use_model: bool = False,
    max_people: int = 8,
) -> tuple[list[Merged], dict[str, str], list[str], list[str]]:
    """People named at the company, merged across sources; identifiers the structured
    sources returned; and which sources produced anything."""
    roles = roles or DEFAULT_ROLES
    sightings: list[Sighting] = []
    ids: dict[str, str] = {}
    used: list[str] = []
    problems: list[str] = []

    if "team_page" in sources:
        pages, trouble = await _leadership_pages(tools, domain, known_leadership_url)
        if trouble:
            problems.append(trouble)
        for page in pages:
            found = people_from_json_ld(page.metadata or {}, url=str(page.url))
            found += people_from_text(str(page.text or ""), url=str(page.url), domain=domain)
            if (
                not found
                and use_model
                and tools.llm is not None
                and page.url.rstrip("/") != f"https://{domain}"
            ):
                found = await people_from_page(
                    tools.llm, tools.usage, page, company=company, domain=domain
                )
            if found:
                sightings += found
                ids.setdefault("leadership_url", str(page.url))
                if "team_page" not in used:
                    used.append("team_page")
                if len({s.name_key for s in sightings}) >= max_people:
                    break

    if "wikidata" in sources and tools.wikidata is not None:
        try:
            item, found = await tools.wikidata.people(tools.usage, company, domain)
        except ProviderError as exc:
            log.info("osint.wikidata_failed", domain=domain, error=str(exc))
            problems.append(f"wikidata: {exc}")
            item, found = "", []
        if item:
            ids["wikidata_id"] = item
        if found:
            sightings += found
            used.append("wikidata")

    if "companies_house" in sources and tools.companies_house is not None:
        try:
            number, found = await tools.companies_house.people(tools.usage, company)
        except ProviderError as exc:
            log.info("osint.companies_house_failed", domain=domain, error=str(exc))
            problems.append(f"companies_house: {exc}")
            number, found = "", []
        if number:
            ids["company_number"] = number
        if found:
            sightings += found
            used.append("companies_house")

    # Search is last: it is the noisiest source and the one that costs a model call to
    # read. Skipped when the free sources already covered the roles asked for.
    covered = {s.name_key for s in sightings if matches_roles(s.title, roles)}
    if tools.search is not None and len(covered) < min(max_people, 2):
        if "search" in sources:
            found = await people_from_search(
                tools.llm if use_model and tools.llm is not None else _NoModel(),
                tools.search,
                tools.usage,
                company=company,
                domain=domain,
                roles=roles,
            )
            if found:
                sightings += found
                used.append("search")
        if "press" in sources and use_model and tools.llm is not None:
            found = await people_from_search(
                tools.llm,
                tools.search,
                tools.usage,
                company=company,
                domain=domain,
                roles=roles,
                press=True,
            )
            if found:
                sightings += found
                used.append("press")

    merged = merge_sightings(sightings)
    return merged, ids, used, problems


class _NoModel:
    """Stands in for a model when none may be used: search snippets then yield only
    profile titles, which `people_from_search` reads without one."""

    async def json_object(self, *_: Any, **__: Any) -> tuple[dict[str, Any], None]:
        return {"people": []}, None


async def find_address(
    tools: Tools,
    domain: str,
    first: str,
    last: str,
    *,
    use_vendor: bool = True,
    problems: list[str] | None = None,
) -> tuple[str, str, str] | None:
    """(email, status, provenance) for a named person, or None.

    The mail server first, because it is free and its yes is the strongest there is
    short of a delivery; the vendor's finder second, when configured and allowed.
    """
    try:
        verdict = await tools.verifier.find_pattern(first, last, domain)
    except Exception as exc:  # noqa: BLE001 - a verifier fault must not stop the build
        log.info("osint.find_pattern_failed", domain=domain, error=str(exc))
        if problems is not None:
            problems.append(f"mail server: {type(exc).__name__}: {exc}")
        verdict = None
    if verdict is not None and verdict.status in ("valid", "probable"):
        provenance = "pattern_verified" if verdict.status == "valid" else "pattern_probable"
        return verdict.email, verdict.status, provenance
    if use_vendor and tools.contacts is not None:
        finder = getattr(tools.contacts, "email_finder", None)
        if finder is None:
            vendors = getattr(tools.contacts, "vendors", [])
            finder = next(
                (getattr(v, "email_finder", None) for v in vendors if hasattr(v, "email_finder")),
                None,
            )
        if finder is not None:
            try:
                contact = await finder(tools.usage, domain, first, last)
            except ProviderError as exc:
                log.info("osint.vendor_finder_failed", domain=domain, error=str(exc))
                contact = None
            if contact is not None and contact.email and contact.verification != "invalid":
                return contact.email, contact.verification or "unverified", "vendor"
    return None


async def build_organisation(
    tools: Tools,
    *,
    domain: str,
    company: str = "",
    roles: list[str] | None = None,
    industries: tuple[str, ...] | list[str] = (),
    sources: tuple[str, ...] = ALL_SOURCES,
    use_model: bool = False,
    find_addresses: bool = True,
    use_vendor: bool = True,
    max_people: int = 5,
    max_addresses: int = 3,
) -> Built:
    """Run the sources for one company, write everything to the directory, return it."""
    domain = domain.strip().lower()
    org = await directory_repo.get_organisation(domain)
    company = company or (org or {}).get("name") or domain.split(".", 1)[0].capitalize()
    known_url = str((org or {}).get("leadership_url") or "")
    await directory_repo.upsert_organisation(domain, name=company, industries=industries)

    merged, ids, used, problems = await find_people(
        tools,
        domain=domain,
        company=company,
        roles=roles,
        sources=sources,
        known_leadership_url=known_url,
        use_model=use_model,
        max_people=max(max_people, 8),
    )
    built = Built(
        domain=domain,
        leadership_url=ids.get("leadership_url", known_url),
        wikidata_id=ids.get("wikidata_id", ""),
        company_number=ids.get("company_number", ""),
        sources_used=used,
        problems=problems,
    )

    seen_ids: list[str] = []
    for person in merged:
        best = min(person.sightings, key=lambda s: _SOURCE_ORDER.get(s.source, 9))
        person_id = await directory_repo.record_sighting(
            domain,
            person.first_name,
            person.last_name,
            title=person.title,
            source=best.source,
            url=best.url,
            quote=best.quote,
            email=person.email,
            email_status="unverified" if person.email else "",
            email_provenance="published" if person.email else "",
        )
        for other in person.sightings:
            if other is not best:
                await directory_repo.record_sighting(
                    domain,
                    person.first_name,
                    person.last_name,
                    title=other.title,
                    source=other.source,
                    url=other.url,
                    quote=other.quote,
                )
        seen_ids.append(person_id)
        built.people.append(
            FoundPerson(
                person_id=person_id,
                first_name=person.first_name,
                last_name=person.last_name,
                title=person.title,
                source=best.source,
                url=best.url,
                quote=best.quote,
                email=person.email,
                email_status="unverified" if person.email else "",
                email_provenance="published" if person.email else "",
            )
        )

    if built.leadership_url and "team_page" in used:
        await directory_repo.reconcile_page(domain, built.leadership_url, seen_ids)

    if find_addresses:
        wanted = [p for p in built.people if matches_roles(p.title, roles or DEFAULT_ROLES)]
        for found_person in wanted[:max_addresses]:
            stored = await directory_repo.get_person(found_person.person_id)
            if stored is not None and stored.usable_address:
                found_person.email = stored.email
                found_person.email_status = stored.email_status
                found_person.email_provenance = stored.email_provenance
                continue
            first, last = split_name(found_person.name)
            answer = await find_address(
                tools, domain, first, last, use_vendor=use_vendor, problems=built.problems
            )
            if answer is None:
                continue
            email, status, provenance = answer
            await directory_repo.set_address(
                found_person.person_id,
                email,
                status,
                provenance,
                source="vendor" if provenance == "vendor" else "pattern",
            )
            found_person.email = email
            found_person.email_status = status
            found_person.email_provenance = provenance
            built.addresses_found += 1

    await directory_repo.upsert_organisation(
        domain,
        name=company,
        leadership_url=built.leadership_url,
        wikidata_id=built.wikidata_id,
        company_number=built.company_number,
        searched=True,
    )
    return built


_SOURCE_ORDER = {
    "team_page": 0,
    "wikidata": 1,
    "companies_house": 1,
    "press_release": 2,
    "profile_title": 3,
    "search": 4,
}

__all__ = [
    "ALL_SOURCES",
    "DECISION_MAKER_FUNCTIONS",
    "DEFAULT_ROLES",
    "Built",
    "FoundPerson",
    "Tools",
    "build_organisation",
    "find_address",
    "find_people",
]
