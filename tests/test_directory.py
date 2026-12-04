"""The decision-maker directory in Postgres, and the node and tick that feed it.

Providers are faked; the tables, the ranking rules and the write-back paths are real.
What is proved: a person is one row however many sources name them, a worse address
never replaces a better one, what a send teaches reaches the row, an opt-out hides the
person from every workspace, and a company the directory knows costs a campaign nothing.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from core import db
from core.nodes import handlers
from core.osint import finder
from core.providers.base import UsageContext
from core.providers.fetch import Page
from core.providers.verify import Verification
from core.repositories import directory, domains
from core.repositories import leads as leads_repo
from tests.conftest import requires_db
from tests.test_execution import FakeVerifier, context, fund_for_contacts, make_campaign

pytestmark = requires_db

TEAM_PAGE = Page(
    url="https://acme.test/team",
    status=200,
    title="Team – Acme",
    text=(
        "Meet the team\nPriya Sharma\nChief Executive Officer\nRahul Mehta\nCTO\n"
        "Sam Jones\nEngineer\n"
    ),
    links=["https://acme.test/team"],
)


class PageFetcher:
    """Answers every URL with one page and counts the asks."""

    def __init__(self, page: Page | None = TEAM_PAGE) -> None:
        self.page = page
        self.urls: list[str] = []

    async def fetch(self, _ctx: Any, url: str, **_: Any) -> Page:
        self.urls.append(url)
        if self.page is None:
            raise AssertionError("the directory should have answered without a fetch")
        return self.page


def confirmed(email: str) -> Verification:
    return Verification(email, "valid", "pattern_confirmed", "smtp", pattern="first.last")


def tools(fetcher: Any, verifier: Any) -> finder.Tools:
    return finder.Tools(
        usage=UsageContext(workspace_id="", campaign_id=None, node_id="test"),
        fetcher=fetcher,
        verifier=verifier,
    )


# ── The tables ──────────────────────────────────────────────────────────────


async def test_a_person_is_one_row_and_the_better_title_wins(clean_db: None) -> None:
    await directory.upsert_organisation("acme.test", name="Acme", industries=("Fintech",))
    a = await directory.record_sighting(
        "acme.test", "Priya", "Sharma", title="Director", source="companies_house", url="ch"
    )
    b = await directory.record_sighting(
        "acme.test",
        "Dr. Priya",
        "Sharma",
        title="Chief Executive Officer",
        source="team_page",
        url="t",
    )
    c = await directory.record_sighting(
        "acme.test", "Priya", "Sharma", title="Director", source="companies_house", url="ch"
    )
    assert a == b == c
    people = await directory.people_at("acme.test")
    assert [(p.name, p.title, p.function) for p in people] == [
        ("Priya Sharma", "Chief Executive Officer", "ceo")
    ]
    assert await db.fetchval("SELECT count(*) FROM directory_evidence WHERE person_id = $1", a) == 3
    org = await directory.get_organisation("acme.test")
    assert org is not None and org["industries"] == ["fintech"]
    await directory.upsert_organisation("acme.test", industries=("Payments",))
    org = await directory.get_organisation("acme.test")
    assert (
        org is not None and org["industries"] == ["fintech", "payments"] and org["name"] == "Acme"
    )


async def test_people_are_filtered_by_role_and_ordered_by_seniority(clean_db: None) -> None:
    await directory.upsert_organisation("acme.test")
    for first, last, title in [
        ("Sam", "Jones", "Head of Sales"),
        ("Priya", "Sharma", "CEO"),
        ("Rahul", "Mehta", "Chief Technology Officer"),
        ("Lee", "Chan", "Assistant to the CEO"),
    ]:
        await directory.record_sighting(
            "acme.test", first, last, title=title, source="team_page", url="t"
        )
    assert [p.name for p in await directory.people_at("acme.test")] == [
        "Priya Sharma",
        "Rahul Mehta",
        "Sam Jones",
        "Lee Chan",
    ]
    assert [p.name for p in await directory.people_at("acme.test", roles=["CEO"])] == [
        "Priya Sharma"
    ]
    assert [p.name for p in await directory.people_at("acme.test", roles=["CXO"])] == [
        "Priya Sharma",
        "Rahul Mehta",
    ]
    assert await directory.people_at("acme.test", roles=["CFO"]) == []


async def test_a_worse_address_never_replaces_a_better_one(clean_db: None) -> None:
    await directory.upsert_organisation("acme.test")
    pid = await directory.record_sighting(
        "acme.test", "Priya", "Sharma", title="CEO", source="team_page", url="t"
    )
    assert await directory.set_address(
        pid, "priya@acme.test", "valid", "pattern_verified", source="pattern"
    )
    assert not await directory.set_address(
        pid, "p.sharma@acme.test", "probable", "pattern_probable", source="pattern"
    )
    person = await directory.get_person(pid)
    assert person is not None and person.email == "priya@acme.test" and person.usable_address
    # A fresh answer at the same level replaces: the newer check is the truer one.
    assert await directory.set_address(
        pid, "priya.sharma@acme.test", "valid", "vendor", source="vendor"
    )
    person = await directory.get_person(pid)
    assert person is not None and person.email == "priya.sharma@acme.test"


async def test_what_a_send_teaches_reaches_the_row(clean_db: None) -> None:
    await directory.upsert_organisation("acme.test")
    pid = await directory.record_sighting(
        "acme.test", "Priya", "Sharma", title="CEO", source="team_page", url="t"
    )
    await directory.set_address(
        pid, "priya@acme.test", "probable", "pattern_probable", source="pattern"
    )

    # Through the domains repository, the way the reply and send handlers call it.
    await domains.record_outcome("Priya@Acme.test", "delivered", pattern="first")
    person = await directory.get_person(pid)
    assert person is not None and (person.email_status, person.email_provenance) == (
        "valid",
        "delivered",
    )

    await domains.record_outcome("priya@acme.test", "bounced", smtp_code=550)
    person = await directory.get_person(pid)
    assert person is not None and person.email_status == "invalid" and not person.usable_address
    assert await directory.people_at("acme.test", usable_only=True) == []


async def test_an_opt_out_hides_the_person_everywhere_and_forget_deletes(clean_db: None) -> None:
    await directory.upsert_organisation("acme.test")
    pid = await directory.record_sighting(
        "acme.test", "Priya", "Sharma", title="CEO", source="team_page", url="t"
    )
    await directory.set_address(
        pid, "priya@acme.test", "valid", "pattern_verified", source="pattern"
    )
    assert await directory.opt_out("PRIYA@acme.test", "unsubscribed_by_reply") == 1
    assert await directory.people_at("acme.test") == []
    assert len(await directory.people_at("acme.test", include_opted_out=True)) == 1
    assert await directory.forget(email="priya@acme.test") == 1
    assert await directory.get_person(pid) is None


async def test_stale_people_are_unconfirmed_by_a_reread_and_purged_by_time(clean_db: None) -> None:
    await directory.upsert_organisation("acme.test")
    keep = await directory.record_sighting(
        "acme.test",
        "Priya",
        "Sharma",
        title="CEO",
        source="team_page",
        url="https://acme.test/team",
    )
    gone = await directory.record_sighting(
        "acme.test", "Old", "Boss", title="CFO", source="team_page", url="https://acme.test/team"
    )
    assert await directory.reconcile_page("acme.test", "https://acme.test/team", [keep]) == 1
    assert [p.name for p in await directory.people_at("acme.test")] == ["Priya Sharma"]
    assert (await directory.get_person(gone)).status == "unconfirmed"  # type: ignore[union-attr]

    await db.execute(
        "UPDATE directory_people SET last_seen_at = now() - interval '400 days' WHERE id = $1", gone
    )
    assert await directory.purge_expired() == 1
    assert await directory.get_person(gone) is None
    stats = await directory.stats()
    assert (stats["organisations"], stats["people"]) == (1, 1)


# ── The finder ──────────────────────────────────────────────────────────────


async def test_building_a_company_records_people_with_evidence_and_an_address(
    clean_db: None,
) -> None:
    fetcher = PageFetcher()
    verifier = FakeVerifier(
        patterns={"priya.sharma@acme.test": confirmed("priya.sharma@acme.test")}
    )
    built = await finder.build_organisation(
        tools(fetcher, verifier), domain="acme.test", company="Acme", sources=("team_page",)
    )
    assert built.sources_used == ["team_page"]
    assert [(p.name, p.title) for p in built.people] == [
        ("Priya Sharma", "Chief Executive Officer"),
        ("Rahul Mehta", "CTO"),
    ]
    assert built.addresses_found == 1
    people = await directory.people_at("acme.test")
    assert people[0].email == "priya.sharma@acme.test" and people[0].email_status == "valid"
    assert people[0].evidence_url == "https://acme.test/team"
    assert people[0].evidence_quote == "Priya Sharma\nChief Executive Officer"
    org = await directory.get_organisation("acme.test")
    assert org is not None and org["searched_at"] is not None and org["leadership_url"]


# ── The node ────────────────────────────────────────────────────────────────


async def _organisation_lead(workspace: dict, campaign_id: str) -> list[str]:
    return await leads_repo.upsert_many(
        workspace["id"],
        campaign_id,
        [
            {
                "external_key": "organisation:acme.test",
                "organisation_name": "Acme",
                "domain": "acme.test",
            }
        ],
    )


async def test_find_decision_makers_fans_out_to_people_and_then_costs_nothing(
    clean_db: None, workspace: dict
) -> None:
    await fund_for_contacts(workspace, 4)
    campaign_id = await make_campaign(workspace)
    lead_ids = await _organisation_lead(workspace, campaign_id)
    config = {
        "roles": ["CEO", "CTO"],
        "sources": ["team_page"],
        "use_model": False,
        "use_vendor": False,
    }

    ctx = context(workspace, campaign_id, "find_decision_makers", config, lead_ids)
    ctx.fetch_provider = PageFetcher()
    ctx.verify_provider = FakeVerifier(
        patterns={"priya.sharma@acme.test": confirmed("priya.sharma@acme.test")}
    )
    ctx.search_provider = None
    first = await handlers.HANDLERS["find_decision_makers"](ctx)
    assert first.stats["people"] == 2 and first.stats["from_sources"] == 1
    people = await leads_repo.get_many(first.lead_ids)
    by_name = {p["data"]["contact_name"]: p for p in people}
    assert by_name["Priya Sharma"]["email"] == "priya.sharma@acme.test"
    assert by_name["Priya Sharma"]["data"]["function"] == "ceo"
    assert by_name["Priya Sharma"]["data"]["evidence_url"] == "https://acme.test/team"
    assert by_name["Rahul Mehta"]["email"] == ""
    assert first.stats["with_address"] == 1

    # A second campaign meets the same company: answered from the directory, no fetch.
    other = await make_campaign(workspace)
    other_ids = await _organisation_lead(workspace, other)
    ctx2 = context(workspace, other, "find_decision_makers", config, other_ids)
    ctx2.fetch_provider = PageFetcher(page=None)
    ctx2.verify_provider = FakeVerifier()
    ctx2.search_provider = None
    second = await handlers.HANDLERS["find_decision_makers"](ctx2)
    assert second.stats["from_directory"] == 1 and second.stats["people"] == 2
    assert ctx2.fetch_provider.urls == []


async def test_find_contact_answers_from_the_directory_first(
    clean_db: None, workspace: dict
) -> None:
    await fund_for_contacts(workspace)
    await directory.upsert_organisation("acme.test", name="Acme")
    pid = await directory.record_sighting(
        "acme.test", "Priya", "Sharma", title="CEO", source="team_page", url="t"
    )
    await directory.set_address(
        pid, "priya@acme.test", "valid", "pattern_verified", source="pattern"
    )
    campaign_id = await make_campaign(workspace)
    lead_ids = await _organisation_lead(workspace, campaign_id)
    ctx = context(
        workspace,
        campaign_id,
        "find_contact",
        {"prefer_roles": ["CEO"], "use_vendor": False},
        lead_ids,
    )
    ctx.fetch_provider = PageFetcher(page=None)
    ctx.verify_provider = FakeVerifier()
    outcome = await handlers.find_contact(ctx)
    assert outcome.stats["by_directory"] == 1
    lead = (await leads_repo.get_many(lead_ids))[0]
    assert lead["email"] == "priya@acme.test" and lead["data"]["contact_provenance"] == "directory"


# ── The tick ────────────────────────────────────────────────────────────────


class FakeWikidata:
    async def companies(
        self, _ctx: Any, *, industry: str, country: str = "", limit: int = 50, offset: int = 0
    ):  # noqa: ANN201
        return [("acme.test", "Acme"), ("globex.test", "Globex")] if offset == 0 else []

    async def people(self, _ctx: Any, _company: str, _domain: str):  # noqa: ANN201
        return "", []


async def test_the_tick_discovers_builds_and_rechecks_on_its_own(clean_db: None) -> None:
    from worker.handlers import directory as tick

    await db.execute(
        "INSERT INTO directory_targets (industry, location, roles) VALUES ('fintech', '', '{CEO}')"
    )
    verifier = FakeVerifier(
        patterns={"priya.sharma@acme.test": confirmed("priya.sharma@acme.test")},
        verdicts={"priya.sharma@acme.test": confirmed("priya.sharma@acme.test")},
    )
    t = tools(PageFetcher(), verifier)
    t.wikidata = FakeWikidata()

    assert await tick.discover(t) == 2
    assert await tick.discover(t) == 0, "the second page of Wikidata is empty"
    target = await db.fetchrow("SELECT discovered, cursor FROM directory_targets")
    assert target is not None and target["discovered"] == 2 and target["cursor"]["wikidata_done"]

    assert await tick.build_queued(t, limit=8) == 2
    assert (await directory.stats())["organisations_queued"] == 0
    people = await directory.people_at("acme.test", usable_only=True)
    assert people and people[0].email == "priya.sharma@acme.test"

    await db.execute("UPDATE directory_people SET email_verified_at = now() - interval '100 days'")
    # Only Acme's CEO has an address: the fake server confirms nobody at Globex.
    assert await tick.recheck_addresses(t, limit=10) == 1
    assert not await directory.addresses_due(older_than=timedelta(days=90))
