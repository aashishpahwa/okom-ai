"""Reading people out of public material, with no database and no network.

What is proved here is the grounding: a person exists only when the material names them
in the role, whichever source produced them, and a title means the same function
whichever words a company used for it.
"""

from __future__ import annotations

from typing import Any

import pytest

from core.errors import ProviderError
from core.osint.companies_house import parse_officers
from core.osint.organisations import discovery_queries, is_listing_host
from core.osint.people import (
    Sighting,
    ground_people,
    leadership_urls,
    looks_like_name,
    merge_sightings,
    people_from_json_ld,
    people_from_text,
)
from core.osint.roles import classify_title, is_decision_maker, matches_roles, rank
from core.osint.wikidata import parse_people
from core.providers.base import UsageContext
from core.providers.search import LangSearchProvider, SearchCascade, SearchResult

USAGE = UsageContext(workspace_id="", campaign_id=None, node_id="test")


# ── Roles ───────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("title", "function", "seniority"),
    [
        ("Chief Executive Officer", "ceo", "c_level"),
        ("CEO & Co-Founder", "founder", "founder"),
        ("Founder", "founder", "founder"),
        ("Chief Technology Officer", "cto", "c_level"),
        ("Chief People Officer", "chro", "c_level"),
        ("Chief Revenue Officer", "cro", "c_level"),
        ("Managing Director", "managing_director", "c_level"),
        ("President", "president", "c_level"),
        ("Executive Vice President, Sales", "vp", "vp"),
        ("Head of Sales, EMEA", "head", "head"),
        ("Company Director", "director", "director"),
        ("Chairman of the Board", "chair", "board"),
        ("Assistant to the CEO", "other", "other"),
        ("Former CEO", "other", "other"),
        ("Software Engineer", "other", "other"),
        ("", "other", "other"),
    ],
)
def test_titles_classify_to_one_function(title: str, function: str, seniority: str) -> None:
    role = classify_title(title)
    assert (role.function, role.seniority) == (function, seniority)


def test_the_ceo_and_founders_rank_first() -> None:
    order = sorted(
        ["Head of Sales", "Chief Financial Officer", "Founder", "Director", "CEO"], key=rank
    )
    assert order[:2] in (["Founder", "CEO"], ["CEO", "Founder"])
    assert order[-1] == "Director"


def test_role_words_match_on_function_not_substring() -> None:
    assert matches_roles("Chief Executive Officer", ["CEO"])
    assert not matches_roles("Assistant to the CEO", ["CEO"])
    assert matches_roles("CTO", ["CXO"])
    assert matches_roles("Founder & CEO", ["decision-makers"])
    assert matches_roles("Head of Sales, EMEA", ["Head of Sales"])
    assert not matches_roles("VP Business Development", ["Development Manager"])
    assert matches_roles("anything", [])
    assert is_decision_maker("VP of Engineering") and not is_decision_maker("Engineer")


# ── The page reader ─────────────────────────────────────────────────────────

TEAM_PAGE = """Meet the team
Priya Sharma
Chief Executive Officer
Priya founded Acme in 2015.
Rahul Mehta
CTO
Ana de la Cruz, Head of Sales
John Smith
Software Engineer
Board of Directors
Dr. Wei Zhang – Chief Financial Officer
Marketing Manager
Sam Jones
Learn more
"""


def test_names_followed_by_titles_are_read_without_a_model() -> None:
    people = people_from_text(TEAM_PAGE, url="https://acme.com/team", domain="acme.com")
    assert [(p.name, p.title) for p in people] == [
        ("Priya Sharma", "Chief Executive Officer"),
        ("Rahul Mehta", "CTO"),
        ("Ana de la Cruz", "Head of Sales"),
        ("Wei Zhang", "Chief Financial Officer"),
    ]
    assert people[0].quote == "Priya Sharma\nChief Executive Officer"
    assert all(p.source == "team_page" and p.url == "https://acme.com/team" for p in people)


def test_job_titles_and_headings_are_not_names() -> None:
    for line in ("Software Engineer", "Meet The Team", "Acme Ltd", "Head of Sales", "Priya"):
        assert not looks_like_name(line), line
    for line in ("Priya Sharma", "Dr. Wei Zhang", "Ana de la Cruz", "J. Robert Oppenheimer"):
        assert looks_like_name(line), line


def test_json_ld_people_need_a_decision_making_job_title() -> None:
    metadata = {
        "json_ld": [
            {
                "@type": "Organization",
                "employee": [
                    {"@type": "Person", "name": "Priya Sharma", "jobTitle": "CEO"},
                    {"@type": "Person", "name": "Sam Jones", "jobTitle": "Engineer"},
                    {"@type": "Person", "name": "Mononym", "jobTitle": "CTO"},
                ],
            }
        ]
    }
    people = people_from_json_ld(metadata, url="https://acme.com")
    assert [(p.name, p.title) for p in people] == [("Priya Sharma", "CEO")]


# ── The model reader is held to its quotes ─────────────────────────────────

MATERIAL = (
    "About Acme. Priya Sharma, our chief executive, joined from Globex. "
    "Reach her at priya@acme.com. Rahul Mehta leads engineering as CTO."
)


def test_a_person_needs_a_verbatim_quote_that_names_them() -> None:
    answer = {
        "people": [
            {
                "name": "Priya Sharma",
                "title": "CEO",
                "evidence": "Priya Sharma, our chief executive",
            },
            {"name": "Rahul Mehta", "title": "CTO", "evidence": "Rahul heads up the tech team"},
            {"name": "Sam Jones", "title": "COO", "evidence": "Priya Sharma, our chief executive"},
            {"name": "Rahul Mehta", "title": "CTO", "evidence": "Rahul Mehta leads engineering"},
        ]
    }
    people = ground_people(answer, MATERIAL, source="team_page", url="u", domain="acme.com")
    assert [p.name for p in people] == ["Priya Sharma", "Rahul Mehta"]


def test_a_printed_address_is_kept_only_when_printed_and_on_the_domain() -> None:
    answer = {
        "people": [
            {
                "name": "Priya Sharma",
                "title": "CEO",
                "evidence": "Priya Sharma, our chief executive",
                "email": "priya@acme.com",
            },
            {
                "name": "Rahul Mehta",
                "title": "CTO",
                "evidence": "Rahul Mehta leads engineering",
                "email": "rahul@acme.com",
            },
        ]
    }
    people = ground_people(answer, MATERIAL, source="team_page", url="u", domain="acme.com")
    assert [p.email for p in people] == ["priya@acme.com", ""]


# ── Merging sources ─────────────────────────────────────────────────────────


def test_sightings_merge_by_name_and_the_best_source_names_the_title() -> None:
    sightings = [
        Sighting("Priya", "Sharma", "Director", "companies_house", "https://ch/1"),
        Sighting(
            "Dr. Priya", "Sharma", "Chief Executive Officer", "team_page", "https://acme.com/team"
        ),
        Sighting("Priya", "Sharma", "CEO at Acme", "profile_title", "https://li/priya"),
        Sighting("Rahul", "Mehta", "Chief Technology Officer", "wikidata", "https://wd/Q1"),
    ]
    merged = merge_sightings(sightings)
    assert [(m.name, m.title, len(m.sightings)) for m in merged] == [
        ("Priya Sharma", "Chief Executive Officer", 3),
        ("Rahul Mehta", "Chief Technology Officer", 1),
    ]


# ── Structured sources ──────────────────────────────────────────────────────


def test_wikidata_people_come_only_from_the_item_on_the_domain() -> None:
    def row(item: str, site: str, prop: str, person: str, label: str, end: str = "") -> dict:
        out: dict[str, Any] = {
            "item": {"value": f"http://www.wikidata.org/entity/{item}"},
            "site": {"value": site},
            "prop": {"value": f"http://www.wikidata.org/entity/{prop}"},
            "person": {"value": f"http://www.wikidata.org/entity/{person}"},
            "personLabel": {"value": label},
        }
        if end:
            out["end"] = {"value": end}
        return out

    rows = [
        row("Q1", "https://www.acme.com/", "P169", "Q10", "Priya Sharma"),
        row("Q1", "https://www.acme.com/", "P169", "Q11", "Old Boss", end="2020-01-01"),
        row("Q1", "https://www.acme.com/", "P112", "Q12", "Rahul Mehta"),
        row("Q1", "https://www.acme.com/", "P488", "Q13", "Q13"),
        row("Q2", "https://acme.org/", "P169", "Q20", "Someone Else"),
    ]
    item, people = parse_people(rows, "acme.com")
    assert item == "Q1"
    assert [(p.name, p.title) for p in people] == [
        ("Priya Sharma", "Chief Executive Officer"),
        ("Rahul Mehta", "Founder"),
    ]
    assert people[0].url == "https://www.wikidata.org/wiki/Q10"


def test_companies_house_officers_are_active_directors_with_their_occupation() -> None:
    payload = {
        "items": [
            {
                "name": "SHARMA, Priya Anjali",
                "officer_role": "director",
                "occupation": "Chief Executive Officer",
            },
            {"name": "MEHTA, Rahul", "officer_role": "director", "occupation": "Company Director"},
            {"name": "JONES, Sam", "officer_role": "director", "resigned_on": "2024-01-01"},
            {"name": "ACME SECRETARIES LTD", "officer_role": "corporate-secretary"},
        ]
    }
    people = parse_officers(payload, "01234567")
    assert [(p.name, p.title) for p in people] == [
        ("Priya Sharma", "Chief Executive Officer"),
        ("Rahul Mehta", "Director"),
    ]


# ── Search ──────────────────────────────────────────────────────────────────


class Engine:
    def __init__(self, answer: list[SearchResult] | Exception) -> None:
        self.answer = answer
        self.calls = 0

    async def search(self, _ctx: Any, _query: str, **_: Any) -> list[SearchResult]:
        self.calls += 1
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


async def test_the_cascade_falls_through_a_failing_engine_and_stops_at_an_answer() -> None:
    hit = [SearchResult("t", "https://acme.com", "c")]
    broken = Engine(ProviderError("searxng", "down", retryable=True))
    empty = Engine([])
    good = Engine(hit)
    assert await SearchCascade([broken, empty, good]).search(USAGE, "q") == hit
    assert (broken.calls, empty.calls, good.calls) == (1, 1, 1)
    assert await SearchCascade([empty, good]).search(USAGE, "q") == hit
    assert await SearchCascade([empty]).search(USAGE, "q") == []
    with pytest.raises(ProviderError):
        await SearchCascade([broken]).search(USAGE, "q")


async def test_langsearch_answers_are_read_into_results(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = LangSearchProvider("key")
    seen: dict[str, Any] = {}

    async def request(method: str, url: str, **kwargs: Any) -> dict[str, Any]:
        seen.update(method=method, url=url, **kwargs)
        return {
            "code": 200,
            "data": {
                "webPages": {
                    "value": [
                        {
                            "name": "Acme – Team",
                            "url": "https://acme.com/team",
                            "snippet": "Priya Sharma, CEO",
                        },
                        {"name": "no url", "snippet": "x"},
                    ]
                }
            },
        }

    async def meter(*_: Any, **__: Any) -> int:
        return 0

    monkeypatch.setattr(provider, "_request", request)
    monkeypatch.setattr(provider, "_meter", meter)
    results = await provider.search(USAGE, "acme ceo", max_results=3)
    assert [(r.title, r.url, r.content) for r in results] == [
        ("Acme – Team", "https://acme.com/team", "Priya Sharma, CEO")
    ]
    assert seen["json_body"]["count"] == 3
    assert seen["headers"]["Authorization"] == "Bearer key"


# ── Where to look ───────────────────────────────────────────────────────────


def test_leadership_urls_prefer_known_paths_then_same_site_links() -> None:
    urls = leadership_urls(
        "acme.com",
        [
            "https://acme.com/our-leadership-team",
            "https://other.com/team",
            "https://acme.com/blog",
            "mailto:hello@acme.com",
            "https://acme.com/team",
        ],
    )
    assert urls[0] == "https://acme.com/team"
    assert "https://acme.com/our-leadership-team" in urls
    assert not any("other.com" in u or "blog" in u or "mailto" in u for u in urls)
    assert len(urls) == len(set(urls))


def test_discovery_queries_and_listing_hosts() -> None:
    assert "fintech companies London" in discovery_queries("fintech", "London")
    assert is_listing_host("https://www.crunchbase.com/hub/fintech")
    assert not is_listing_host("https://acme.com")
