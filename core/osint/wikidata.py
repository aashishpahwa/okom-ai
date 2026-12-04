"""Who runs a company, according to Wikidata.

Free, structured and global: for any company with an item, Wikidata records its chief
executive (P169), chair (P488), founders (P112), directors and managers (P1037) and board
members (P3320), each statement dated when the editors knew the dates. Coverage is the
larger and better-known companies; a fifty-person firm is rarely there, and the finder
falls through to the company's own pages for those.

Two calls per company: a name search for candidate items, then one SPARQL query that
returns the official website and the people for those candidates together. The item is
accepted only when its official website (P856) is on the company's domain. A name match
alone is not enough: "Apex" is many companies.
"""

from __future__ import annotations

import re
from typing import Any

from core.osint.people import Sighting
from core.providers.base import Provider, UsageContext

SEARCH_API = "https://www.wikidata.org/w/api.php"
SPARQL = "https://query.wikidata.org/sparql"
USER_AGENT = "OkomDirectory/1.0 (https://okom.ai; hello@okom.ai)"

# Property -> the title Wikidata's statement implies. P1037 is "director / manager" and
# covers managing directors and general managers; the label is deliberately the generic
# one, so a team page saying "CEO" outranks it in `merge_sightings`.
PEOPLE_PROPERTIES = {
    "P169": "Chief Executive Officer",
    "P488": "Chair",
    "P112": "Founder",
    "P1037": "Managing Director",
    "P3320": "Board Member",
}


class WikidataProvider(Provider):
    name = "wikidata"

    def __init__(self) -> None:
        super().__init__("")

    async def _get(self, url: str, params: dict[str, Any]) -> dict[str, Any]:
        return await self._request(
            "GET",
            url,
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
            params=params,
        )

    async def candidates(self, ctx: UsageContext, company: str, *, limit: int = 5) -> list[str]:
        """Item ids whose label or alias matches the company name."""
        payload = await self._get(
            SEARCH_API,
            {
                "action": "wbsearchentities",
                "search": company,
                "language": "en",
                "type": "item",
                "limit": limit,
                "format": "json",
            },
        )
        await self._meter(ctx, "query", 1, metadata={"company": company[:100]})
        return [
            str(row["id"])
            for row in payload.get("search") or []
            if isinstance(row, dict) and str(row.get("id", "")).startswith("Q")
        ]

    async def people(
        self, ctx: UsageContext, company: str, domain: str
    ) -> tuple[str, list[Sighting]]:
        """(item id, sightings) for the company whose official website is on `domain`."""
        ids = await self.candidates(ctx, company)
        if not ids:
            return "", []
        values = " ".join(f"wd:{qid}" for qid in ids)
        props = " ".join(f"wdt:{p}" for p in PEOPLE_PROPERTIES)
        query = f"""
SELECT ?item ?site ?prop ?person ?personLabel ?end WHERE {{
  VALUES ?item {{ {values} }}
  ?item wdt:P856 ?site .
  OPTIONAL {{
    VALUES ?prop {{ {props} }}
    ?item ?p ?statement .
    ?statement ?ps ?person .
    ?prop2 wikibase:claim ?p ; wikibase:statementProperty ?ps .
    BIND(?prop2 AS ?propItem)
    FILTER(?propItem IN ({", ".join(f"wd:{p}" for p in PEOPLE_PROPERTIES)}))
    BIND(?propItem AS ?prop)
    OPTIONAL {{ ?statement pq:P582 ?end . }}
  }}
  SERVICE wikibase:label {{ bd:serviceParam wikibase:language "en" . }}
}}
"""
        payload = await self._get(SPARQL, {"query": query, "format": "json"})
        await self._meter(ctx, "query", 1, metadata={"company": company[:100]})
        rows = (payload.get("results") or {}).get("bindings") or []
        item_id, sightings = parse_people(rows, domain)
        return item_id, sightings

    async def entity(self, ctx: UsageContext, label: str) -> str:
        """The item id an English label names, or "" (an industry, a country).

        The first hit for "logistics" can be a film or a journal; `pick_entity` prefers
        a candidate whose description reads like a field, an industry or a place.
        """
        payload = await self._get(
            SEARCH_API,
            {
                "action": "wbsearchentities",
                "search": label,
                "language": "en",
                "type": "item",
                "limit": 7,
                "format": "json",
            },
        )
        await self._meter(ctx, "query", 1, metadata={"label": label[:100]})
        rows = [row for row in payload.get("search") or [] if isinstance(row, dict)]
        return pick_entity(rows, label)

    async def companies(
        self,
        ctx: UsageContext,
        *,
        industry: str,
        country: str = "",
        limit: int = 50,
        offset: int = 0,
    ) -> list[tuple[str, str]]:
        """(domain, name) for companies in an industry, from Wikidata's own data.

        Free and structured, so it is where the builder starts: every business item with
        an industry (P452) and an official website (P856), optionally in a country (P17),
        that has not been dissolved (P576). Paged by `offset` so the tick can continue
        where it left off.
        """
        industry_id = await self.entity(ctx, industry)
        if not industry_id:
            return []
        country_clause = ""
        if country:
            country_id = await self.entity(ctx, country)
            if country_id:
                country_clause = f"?item wdt:P17 wd:{country_id} ."
        query = f"""
SELECT DISTINCT ?item ?itemLabel ?site WHERE {{
  ?item wdt:P452/wdt:P279* wd:{industry_id} ;
        wdt:P856 ?site .
  {country_clause}
  FILTER NOT EXISTS {{ ?item wdt:P576 ?dissolved . }}
  SERVICE wikibase:label {{ bd:serviceParam wikibase:language "en" . }}
}}
ORDER BY ?item
LIMIT {max(1, min(200, limit))} OFFSET {max(0, offset)}
"""
        payload = await self._get(SPARQL, {"query": query, "format": "json"})
        await self._meter(ctx, "query", 1, metadata={"industry": industry[:80]})
        rows = (payload.get("results") or {}).get("bindings") or []
        out: list[tuple[str, str]] = []
        seen: set[str] = set()
        for row in rows:
            site = _value(row, "site").lower()
            host = re.sub(r"^https?://", "", site).split("/", 1)[0].removeprefix("www.")
            name = _value(row, "itemLabel").strip()
            if not host or "." not in host or host in seen or re.fullmatch(r"Q\d+", name):
                continue
            seen.add(host)
            out.append((host, name))
        return out


# Words in a Wikidata description that say "this is a kind of thing", not a work or a
# person named after one.
_FIELD_WORDS = (
    "industry",
    "sector",
    "field",
    "economic activity",
    "business",
    "type of",
    "class of",
    "practice",
    "activity",
    "service",
    "technology",
    "market",
    "trade",
    "profession",
    "discipline",
    "branch",
    "country",
    "sovereign state",
    "city",
    "region",
    "state",
)
_NOT_A_FIELD = (
    "film",
    "album",
    "song",
    "novel",
    "band",
    "journal",
    "magazine",
    "episode",
    "video game",
    "television",
    "painting",
    "person",
    "footballer",
    "actor",
)


def pick_entity(rows: list[dict[str, Any]], label: str) -> str:
    """The item id among search hits most likely to be the field or place named."""
    wanted = label.strip().lower()
    best = ""
    best_score = -99
    for row in rows:
        qid = str(row.get("id") or "")
        if not qid.startswith("Q"):
            continue
        description = str(row.get("description") or "").lower()
        title = str(row.get("label") or "").lower()
        score = 0
        if title == wanted:
            score += 2
        if any(word in description for word in _FIELD_WORDS):
            score += 3
        if any(word in description for word in _NOT_A_FIELD):
            score -= 4
        if score > best_score:
            best, best_score = qid, score
    return best


def _value(row: dict[str, Any], key: str) -> str:
    cell = row.get(key)
    return str(cell.get("value") or "") if isinstance(cell, dict) else ""


def _qid(uri: str) -> str:
    return uri.rsplit("/", 1)[-1]


def parse_people(rows: list[dict[str, Any]], domain: str) -> tuple[str, list[Sighting]]:
    """Read a SPARQL answer: the item on the company's domain, and its current people."""
    wanted = domain.lower().removeprefix("www.")
    item_id = ""
    sightings: list[Sighting] = []
    seen: set[tuple[str, str]] = set()
    for row in rows:
        site = _value(row, "site").lower()
        host = re.sub(r"^https?://", "", site).split("/", 1)[0].removeprefix("www.")
        if host != wanted:
            continue
        item = _qid(_value(row, "item"))
        if item_id and item != item_id:
            continue
        item_id = item
        if _value(row, "end"):
            continue
        prop = _qid(_value(row, "prop"))
        person = _value(row, "personLabel").strip()
        title = PEOPLE_PROPERTIES.get(prop, "")
        if not person or not title or re.fullmatch(r"Q\d+", person):
            continue
        parts = person.split()
        if len(parts) < 2 or (parts[0], parts[-1]) in seen:
            continue
        seen.add((parts[0], parts[-1]))
        sightings.append(
            Sighting(
                first_name=parts[0],
                last_name=" ".join(parts[1:]),
                title=title,
                source="wikidata",
                url=f"https://www.wikidata.org/wiki/{_qid(_value(row, 'person'))}",
                quote="",
            )
        )
    return item_id, sightings


__all__ = ["PEOPLE_PROPERTIES", "WikidataProvider", "parse_people", "pick_entity"]
