"""The decision-maker directory: who runs which company, with the evidence for it.

Three tables, none scoped to a workspace (the migration says why):

- `directory_organisations`: a company by domain, tagged with the industries it was found
  under and when its sources were last run.
- `directory_people`: a person at that company, their title and function, the address
  Okom has for them and how good it is, and whether they asked not to be contacted.
- `directory_evidence`: every sighting of a person, with the URL and the verbatim quote
  that named them. A row in `directory_people` never exists without one.

What reads and writes here: the `find_decision_makers` node (reads first, writes what it
found), `find_contact` (reads first), the delivery, bounce and reply hooks in
`core/repositories/domains.record_outcome` (an address that delivered is `valid`, one
that bounced is `invalid`), the unsubscribe hook in the reply handler (`opt_out`), and
the worker's `directory.build` tick, which keeps the whole thing moving on its own.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import structlog

from core import db
from core.mail.patterns import split_name
from core.osint.roles import classify_title, matches_roles, rank

log = structlog.get_logger(__name__)

# A person not re-sighted within this is due another look by the refresh tick, and is
# no longer handed to a campaign as current without one.
PERSON_FRESH = timedelta(days=180)
# An address is re-checked against the mail server after this long.
ADDRESS_RECHECK = timedelta(days=90)
# A person nobody has re-confirmed in this long is deleted. Retention is the other half
# of keeping named people at all: the directory holds what is current, not what was.
PERSON_RETENTION = timedelta(days=365)
# How often an organisation's sources are run again, so a new CEO is noticed.
ORGANISATION_REFRESH = timedelta(days=120)

# Better address statuses replace worse ones; a fresher sighting at the same level wins.
_STATUS_RANK = {"valid": 0, "probable": 1, "unverified": 2, "risky": 3, "invalid": 4, "": 5}
_PROVENANCE_RANK = {
    "replied": 0,
    "delivered": 0,
    "published": 1,
    "vendor": 1,
    "pattern_verified": 1,
    "operator": 1,
    "pattern_probable": 2,
    "": 3,
}


@dataclass(slots=True)
class Person:
    id: str
    domain: str
    first_name: str
    last_name: str
    title: str
    function: str
    seniority: str
    email: str
    email_status: str
    email_provenance: str
    status: str
    do_not_contact: bool
    last_seen_at: datetime | None
    email_verified_at: datetime | None
    evidence_url: str = ""
    evidence_quote: str = ""
    evidence_source: str = ""
    organisation_name: str = ""

    @property
    def name(self) -> str:
        return f"{self.first_name} {self.last_name}".strip()

    @property
    def usable_address(self) -> bool:
        """An address a sequence could be given: valid or probable, and not opted out."""
        return (
            bool(self.email)
            and self.email_status in ("valid", "probable")
            and not self.do_not_contact
        )

    def as_lead_fields(self) -> dict[str, Any]:
        fields: dict[str, Any] = {
            "contact_name": self.name,
            "first_name": self.first_name,
            "last_name": self.last_name,
            "contact_role": self.title,
            "function": self.function,
            "seniority": self.seniority,
            "evidence_url": self.evidence_url,
            "evidence_quote": self.evidence_quote,
            "contact_source": self.evidence_url,
            "directory_person_id": self.id,
        }
        if self.email:
            fields.update(
                email_status=self.email_status,
                contact_provenance="directory",
                contact_inferred=False,
                email_verification_method="directory",
                email_verification_reason=self.email_provenance,
            )
        return fields


def name_key(first: str, last: str) -> str:
    f, l = split_name(f"{first} {last}")  # noqa: E741
    return f"{f}.{l}" if l else f


def _person(row: dict[str, Any]) -> Person:
    return Person(
        id=str(row["id"]),
        domain=str(row["domain"]),
        first_name=str(row["first_name"]),
        last_name=str(row["last_name"]),
        title=str(row.get("title") or ""),
        function=str(row.get("function") or "other"),
        seniority=str(row.get("seniority") or "other"),
        email=str(row.get("email") or ""),
        email_status=str(row.get("email_status") or ""),
        email_provenance=str(row.get("email_provenance") or ""),
        status=str(row.get("status") or "current"),
        do_not_contact=bool(row.get("do_not_contact")),
        last_seen_at=row.get("last_seen_at"),
        email_verified_at=row.get("email_verified_at"),
        evidence_url=str(row.get("evidence_url") or ""),
        evidence_quote=str(row.get("evidence_quote") or ""),
        evidence_source=str(row.get("evidence_source") or ""),
        organisation_name=str(row.get("organisation_name") or ""),
    )


_PERSON_SELECT = """
    SELECT p.*, o.name AS organisation_name,
           e.url AS evidence_url, e.quote AS evidence_quote, e.source AS evidence_source
    FROM directory_people p
    JOIN directory_organisations o ON o.domain = p.domain
    LEFT JOIN LATERAL (
        SELECT url, quote, source FROM directory_evidence
        WHERE person_id = p.id AND source NOT IN ('delivery', 'reply', 'pattern', 'vendor')
        ORDER BY seen_at DESC LIMIT 1
    ) e ON true
"""


# ── Organisations ───────────────────────────────────────────────────────────


async def upsert_organisation(
    domain: str,
    *,
    name: str = "",
    industries: tuple[str, ...] | list[str] = (),
    country: str = "",
    description: str = "",
    leadership_url: str = "",
    wikidata_id: str = "",
    company_number: str = "",
    searched: bool = False,
) -> None:
    """Add or update a company. Empty arguments never blank what is already known;
    industries accumulate."""
    tags = sorted({t.strip().lower() for t in industries if str(t).strip()})
    await db.execute(
        """
        INSERT INTO directory_organisations
            (domain, name, industries, country, description, leadership_url, wikidata_id,
             company_number, searched_at)
        VALUES ($1, $2, $3::text[], $4, $5, $6, $7, $8, CASE WHEN $9 THEN now() END)
        ON CONFLICT (domain) DO UPDATE SET
            name = CASE WHEN EXCLUDED.name <> '' THEN EXCLUDED.name
                        ELSE directory_organisations.name END,
            industries = (
                SELECT COALESCE(array_agg(DISTINCT t ORDER BY t), '{}')
                FROM unnest(directory_organisations.industries || EXCLUDED.industries) AS t
            ),
            country = CASE WHEN EXCLUDED.country <> '' THEN EXCLUDED.country
                           ELSE directory_organisations.country END,
            description = CASE WHEN EXCLUDED.description <> '' THEN EXCLUDED.description
                               ELSE directory_organisations.description END,
            leadership_url = CASE WHEN EXCLUDED.leadership_url <> '' THEN EXCLUDED.leadership_url
                                  ELSE directory_organisations.leadership_url END,
            wikidata_id = CASE WHEN EXCLUDED.wikidata_id <> '' THEN EXCLUDED.wikidata_id
                               ELSE directory_organisations.wikidata_id END,
            company_number = CASE WHEN EXCLUDED.company_number <> '' THEN EXCLUDED.company_number
                                  ELSE directory_organisations.company_number END,
            searched_at = COALESCE(EXCLUDED.searched_at, directory_organisations.searched_at)
        """,
        domain.strip().lower(),
        name.strip()[:200],
        tags,
        country.strip()[:80],
        description.strip()[:1000],
        leadership_url.strip()[:500],
        wikidata_id.strip()[:32],
        company_number.strip()[:32],
        searched,
    )


async def get_organisation(domain: str) -> dict[str, Any] | None:
    return db.to_dict(
        await db.fetchrow(
            "SELECT * FROM directory_organisations WHERE domain = $1", domain.strip().lower()
        )
    )


async def organisations_due(
    *, never_searched: bool, older_than: timedelta = ORGANISATION_REFRESH, limit: int = 10
) -> list[dict[str, Any]]:
    """Companies whose sources should run: never run, or run longer ago than `older_than`."""
    if never_searched:
        rows = await db.fetch(
            "SELECT * FROM directory_organisations WHERE searched_at IS NULL"
            " ORDER BY created_at LIMIT $1",
            limit,
        )
    else:
        rows = await db.fetch(
            "SELECT * FROM directory_organisations WHERE searched_at < $1"
            " ORDER BY searched_at LIMIT $2",
            datetime.now(UTC) - older_than,
            limit,
        )
    return db.to_dicts(rows)


# ── People ──────────────────────────────────────────────────────────────────


async def record_sighting(
    domain: str,
    first_name: str,
    last_name: str,
    *,
    title: str,
    source: str,
    url: str,
    quote: str = "",
    email: str = "",
    email_status: str = "",
    email_provenance: str = "",
) -> str:
    """One person seen in one place. Returns the person's id.

    A person is one row per (domain, name). A new sighting makes them `current` again
    and moves `last_seen_at`; the title is replaced when the new one classifies to a
    role and the old one did not, or when the new one is at least as senior. An address
    printed beside the name is kept as `published`, subject to the usual ranking.
    """
    domain = domain.strip().lower()
    key = name_key(first_name, last_name)
    if not key or "." not in key:
        raise ValueError("A sighting needs a first and a last name.")
    role = classify_title(title)
    async with db.transaction() as conn:
        existing = await conn.fetchrow(
            "SELECT id, title, function FROM directory_people WHERE domain = $1 AND name_key = $2"
            " FOR UPDATE",
            domain,
            key,
        )
        if existing is None:
            row = await conn.fetchrow(
                """
                INSERT INTO directory_people
                    (domain, first_name, last_name, name_key, title, function, seniority)
                VALUES ($1, $2, $3, $4, $5, $6, $7)
                RETURNING id
                """,
                domain,
                first_name.strip()[:80],
                last_name.strip()[:80],
                key,
                title.strip()[:120],
                role.function,
                role.seniority,
            )
            person_id = str(row["id"])
        else:
            person_id = str(existing["id"])
            old_has_role = str(existing["function"]) != "other"
            keep_old = (
                not title.strip()
                or (role.function == "other" and old_has_role)
                or (old_has_role and rank(title) > rank(str(existing["title"])))
            )
            await conn.execute(
                """
                UPDATE directory_people
                SET title = CASE WHEN $2 THEN title ELSE $3 END,
                    function = CASE WHEN $2 THEN function ELSE $4 END,
                    seniority = CASE WHEN $2 THEN seniority ELSE $5 END,
                    status = 'current',
                    last_seen_at = now()
                WHERE id = $1
                """,
                person_id,
                bool(keep_old),
                title.strip()[:120],
                role.function,
                role.seniority,
            )
        await conn.execute(
            """
            INSERT INTO directory_evidence (person_id, source, url, quote, claims)
            VALUES ($1, $2, $3, $4, $5::jsonb)
            """,
            person_id,
            source,
            url[:500],
            quote[:400],
            {"title": title.strip()[:120], **({"email": email} if email else {})},
        )
    if email:
        await set_address(
            person_id,
            email,
            email_status or "unverified",
            email_provenance or "published",
            source=source,
            url=url,
            quote=quote,
        )
    return person_id


async def set_address(
    person_id: str,
    email: str,
    status: str,
    provenance: str,
    *,
    source: str,
    url: str = "",
    quote: str = "",
) -> bool:
    """Give a person an address, unless a better one is already on record.

    Better means a higher-ranked status, then a higher-ranked provenance; equal is
    replaced too, because the new answer is fresher. Returns True when the row changed.
    The evidence row is written either way, so a lookup that agreed with the record is
    still on file as a sighting.
    """
    address = email.strip().lower()
    if not address or "@" not in address:
        return False
    async with db.transaction() as conn:
        row = await conn.fetchrow(
            "SELECT email, email_status, email_provenance FROM directory_people WHERE id = $1"
            " FOR UPDATE",
            person_id,
        )
        if row is None:
            return False
        await conn.execute(
            """
            INSERT INTO directory_evidence (person_id, source, url, quote, claims)
            VALUES ($1, $2, $3, $4, $5::jsonb)
            """,
            person_id,
            source,
            url[:500],
            quote[:400],
            {"email": address, "email_status": status, "email_provenance": provenance},
        )
        current = (
            _STATUS_RANK.get(str(row["email_status"]), 5),
            _PROVENANCE_RANK.get(str(row["email_provenance"]), 3),
        )
        proposed = (_STATUS_RANK.get(status, 5), _PROVENANCE_RANK.get(provenance, 3))
        same_address = str(row["email"]) == address
        if not same_address and proposed > current:
            return False
        await conn.execute(
            """
            UPDATE directory_people
            SET email = $2, email_status = $3, email_provenance = $4, email_verified_at = now()
            WHERE id = $1
            """,
            person_id,
            address,
            status,
            provenance,
        )
    return True


async def people_at(
    domain: str,
    *,
    roles: list[str] | tuple[str, ...] = (),
    fresh_within: timedelta | None = PERSON_FRESH,
    usable_only: bool = False,
    include_opted_out: bool = False,
    limit: int = 10,
) -> list[Person]:
    """Current people at a company, most senior first, filtered to the roles asked for."""
    rows = await db.fetch(
        _PERSON_SELECT
        + """
        WHERE p.domain = $1 AND p.status = 'current'
          AND ($2::timestamptz IS NULL OR p.last_seen_at >= $2)
          AND ($3 OR NOT p.do_not_contact)
        ORDER BY p.last_seen_at DESC
        LIMIT 200
        """,
        domain.strip().lower(),
        datetime.now(UTC) - fresh_within if fresh_within else None,
        include_opted_out,
    )
    people = [_person(dict(r)) for r in rows]
    if roles:
        people = [p for p in people if matches_roles(p.title, list(roles))]
    if usable_only:
        people = [p for p in people if p.usable_address]
    people.sort(key=lambda p: (rank(p.title), _STATUS_RANK.get(p.email_status, 5), p.name))
    return people[:limit]


async def get_person(person_id: str) -> Person | None:
    row = await db.fetchrow(_PERSON_SELECT + " WHERE p.id = $1", person_id)
    return _person(dict(row)) if row else None


async def person_by_email(email: str) -> Person | None:
    row = await db.fetchrow(
        _PERSON_SELECT + " WHERE lower(p.email) = $1 LIMIT 1", email.strip().lower()
    )
    return _person(dict(row)) if row else None


async def note_outcome(email: str, outcome: str, *, smtp_code: int = 0) -> bool:
    """What a send taught about an address the directory holds.

    Called from `domains.record_outcome`, so every delivery, bounce and reply Okom sees
    reaches the directory without the handlers knowing it exists. A delivery or a reply
    makes the address `valid`; a hard bounce makes it `invalid`, which `people_at`
    with `usable_only` then excludes.
    """
    address = email.strip().lower()
    if outcome not in ("delivered", "bounced", "replied"):
        return False
    status = "invalid" if outcome == "bounced" else "valid"
    provenance = (
        "delivered" if outcome == "delivered" else ("replied" if outcome == "replied" else "")
    )
    rows = await db.fetch("SELECT id FROM directory_people WHERE lower(email) = $1", address)
    if not rows:
        return False
    for row in rows:
        if outcome == "bounced":
            await db.execute(
                """
                UPDATE directory_people
                SET email_status = 'invalid', email_verified_at = now()
                WHERE id = $1
                """,
                row["id"],
            )
            await db.execute(
                "INSERT INTO directory_evidence (person_id, source, claims)"
                " VALUES ($1, 'delivery', $2::jsonb)",
                row["id"],
                {"email": address, "email_status": "invalid", "smtp_code": smtp_code},
            )
        else:
            await set_address(
                str(row["id"]),
                address,
                status,
                provenance,
                source="reply" if outcome == "replied" else "delivery",
            )
            if outcome == "replied":
                # A reply is also a sighting: the person is there and reading mail.
                await db.execute(
                    "UPDATE directory_people SET last_seen_at = now(), status = 'current'"
                    " WHERE id = $1",
                    row["id"],
                )
    return True


async def opt_out(email: str, reason: str) -> int:
    """A person asked not to be contacted. Honoured for every workspace from now on."""
    address = email.strip().lower()
    if not address:
        return 0
    result = await db.execute(
        """
        UPDATE directory_people
        SET do_not_contact = true, do_not_contact_reason = $2
        WHERE lower(email) = $1 AND NOT do_not_contact
        """,
        address,
        reason[:120],
    )
    return int(result.rsplit(" ", 1)[-1] or 0)


async def forget(*, email: str = "", person_id: str = "", domain: str = "") -> int:
    """Delete a person, or everyone at a domain: a data-subject request, done by hand."""
    if person_id:
        result = await db.execute("DELETE FROM directory_people WHERE id = $1", person_id)
    elif email:
        result = await db.execute(
            "DELETE FROM directory_people WHERE lower(email) = $1", email.strip().lower()
        )
    elif domain:
        result = await db.execute(
            "DELETE FROM directory_people WHERE domain = $1", domain.strip().lower()
        )
    else:
        return 0
    return int(result.rsplit(" ", 1)[-1] or 0)


async def set_status(person_id: str, status: str) -> None:
    if status not in ("current", "left", "unconfirmed"):
        raise ValueError(f"Unknown status {status!r}")
    await db.execute("UPDATE directory_people SET status = $2 WHERE id = $1", person_id, status)


async def reconcile_page(domain: str, url: str, seen_person_ids: list[str]) -> int:
    """After re-reading a leadership page: people it used to name and no longer does
    become `unconfirmed`. Returns how many. `left` is never inferred from absence
    alone; a page redesign is not a resignation."""
    result = await db.execute(
        """
        UPDATE directory_people p
        SET status = 'unconfirmed'
        WHERE p.domain = $1 AND p.status = 'current'
          AND NOT (p.id = ANY($3::uuid[]))
          AND EXISTS (
              SELECT 1 FROM directory_evidence e
              WHERE e.person_id = p.id AND e.source = 'team_page' AND e.url = $2
          )
          AND NOT EXISTS (
              SELECT 1 FROM directory_evidence e
              WHERE e.person_id = p.id AND e.source IN ('reply', 'delivery')
                AND e.seen_at > now() - interval '90 days'
          )
        """,
        domain.strip().lower(),
        url,
        seen_person_ids,
    )
    return int(result.rsplit(" ", 1)[-1] or 0)


async def addresses_due(
    *, older_than: timedelta = ADDRESS_RECHECK, limit: int = 50
) -> list[Person]:
    """Addresses whose last check is older than `older_than`, oldest first."""
    rows = await db.fetch(
        _PERSON_SELECT
        + """
        WHERE p.email <> '' AND p.status = 'current' AND NOT p.do_not_contact
          AND p.email_status NOT IN ('invalid')
          AND (p.email_verified_at IS NULL OR p.email_verified_at < $1)
        ORDER BY p.email_verified_at NULLS FIRST
        LIMIT $2
        """,
        datetime.now(UTC) - older_than,
        limit,
    )
    return [_person(dict(r)) for r in rows]


async def mark_verified(person_id: str, status: str, *, reason: str = "") -> None:
    """The refresh re-checked an address. The status moves; the provenance stays."""
    await db.execute(
        "UPDATE directory_people SET email_status = $2, email_verified_at = now() WHERE id = $1",
        person_id,
        status,
    )
    await db.execute(
        "INSERT INTO directory_evidence (person_id, source, claims)"
        " VALUES ($1, 'pattern', $2::jsonb)",
        person_id,
        {"email_status": status, "reason": reason, "recheck": True},
    )


async def people_without_address(domain: str, *, limit: int = 5) -> list[Person]:
    rows = await db.fetch(
        _PERSON_SELECT
        + """
        WHERE p.domain = $1 AND p.status = 'current' AND NOT p.do_not_contact
          AND (p.email = '' OR p.email_status = 'invalid')
        ORDER BY p.last_seen_at DESC LIMIT $2
        """,
        domain.strip().lower(),
        limit,
    )
    people = [_person(dict(r)) for r in rows]
    people.sort(key=lambda p: rank(p.title))
    return people


async def purge_expired(*, retention: timedelta = PERSON_RETENTION) -> int:
    """Delete people nobody has re-confirmed within the retention period."""
    result = await db.execute(
        "DELETE FROM directory_people WHERE last_seen_at < $1",
        datetime.now(UTC) - retention,
    )
    return int(result.rsplit(" ", 1)[-1] or 0)


# ── The builder's own bookkeeping ───────────────────────────────────────────


async def queued_count() -> int:
    return int(
        await db.fetchval("SELECT count(*) FROM directory_organisations WHERE searched_at IS NULL")
        or 0
    )


async def record_tick(
    *,
    duration_ms: int,
    built: int,
    discovered: int,
    rechecked: int,
    refreshed: int,
    purged: int,
    queued: int,
    errors: list[dict[str, str]],
    crashed: bool,
) -> None:
    """One row per tick of the builder: what it did, and what went wrong."""
    await db.execute(
        """
        INSERT INTO directory_ticks
            (duration_ms, built, discovered, rechecked, refreshed, purged, queued, errors, crashed)
        VALUES ($1, $2, $3, $4, $5, $6, $7, $8::jsonb, $9)
        """,
        duration_ms,
        built,
        discovered,
        rechecked,
        refreshed,
        purged,
        queued,
        errors[:50],
        crashed,
    )
    # Keep a month of ticks: enough to see a pattern, not enough to notice the table.
    await db.execute("DELETE FROM directory_ticks WHERE ran_at < now() - interval '30 days'")


async def recent_ticks(*, limit: int = 10) -> list[dict[str, Any]]:
    """The newest ticks first."""
    rows = await db.fetch("SELECT * FROM directory_ticks ORDER BY ran_at DESC LIMIT $1", limit)
    return db.to_dicts(rows)


async def get_state(key: str) -> dict[str, Any]:
    row = await db.fetchrow("SELECT value FROM directory_state WHERE key = $1", key)
    value = row["value"] if row else None
    return dict(value) if isinstance(value, dict) else {}


async def set_state(key: str, value: dict[str, Any]) -> None:
    await db.execute(
        """
        INSERT INTO directory_state (key, value) VALUES ($1, $2::jsonb)
        ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()
        """,
        key,
        value,
    )


async def seed_targets(targets: list[Any]) -> int:
    """Add targets that do not exist yet. Existing rows, enabled or not, are left alone."""
    added = 0
    for target in targets:
        row = await db.fetchrow(
            """
            INSERT INTO directory_targets (industry, location, roles, max_companies)
            VALUES ($1, $2, $3::text[], $4)
            ON CONFLICT (industry, location) DO NOTHING
            RETURNING id
            """,
            str(target.industry).strip().lower(),
            str(target.location).strip(),
            list(target.roles),
            int(target.max_companies),
        )
        if row is not None:
            added += 1
    return added


# ── Reporting ───────────────────────────────────────────────────────────────


async def stats() -> dict[str, Any]:
    """Counts for the operator: how big the directory is and how much of it is usable."""
    totals = dict(
        await db.fetchrow(
            """
            SELECT
              (SELECT count(*) FROM directory_organisations) AS organisations,
              (SELECT count(*) FROM directory_organisations
                 WHERE searched_at IS NULL) AS organisations_queued,
              (SELECT count(*) FROM directory_people WHERE status = 'current') AS people,
              (SELECT count(*) FROM directory_people
                 WHERE status = 'current' AND email_status IN ('valid', 'probable')
                   AND NOT do_not_contact) AS people_with_usable_address,
              (SELECT count(*) FROM directory_people WHERE do_not_contact) AS opted_out,
              (SELECT count(*) FROM directory_people WHERE status <> 'current') AS not_current
            """
        )
        or {}
    )
    by_function = await db.fetch(
        """
        SELECT function, count(*) AS people,
               count(*) FILTER (WHERE email_status IN ('valid', 'probable')) AS with_address
        FROM directory_people WHERE status = 'current'
        GROUP BY function ORDER BY people DESC
        """
    )
    by_industry = await db.fetch(
        """
        SELECT t AS industry, count(*) AS organisations
        FROM directory_organisations, unnest(industries) AS t
        GROUP BY t ORDER BY organisations DESC LIMIT 50
        """
    )
    return {
        **{k: int(v or 0) for k, v in totals.items()},
        "by_function": db.to_dicts(by_function),
        "by_industry": db.to_dicts(by_industry),
    }


async def export_rows(
    *,
    industries: tuple[str, ...] | list[str] = (),
    functions: tuple[str, ...] | list[str] = (),
    usable_only: bool = True,
    limit: int = 100_000,
) -> list[dict[str, Any]]:
    """Flat rows for a CSV: one person per row with their company and evidence."""
    rows = await db.fetch(
        _PERSON_SELECT
        + """
        WHERE p.status = 'current' AND NOT p.do_not_contact
          AND (cardinality($1::text[]) = 0 OR o.industries && $1::text[])
          AND (cardinality($2::text[]) = 0 OR p.function = ANY($2::text[]))
          AND (NOT $3 OR p.email_status IN ('valid', 'probable'))
        ORDER BY o.domain, p.last_seen_at DESC
        LIMIT $4
        """,
        [t.strip().lower() for t in industries if t.strip()],
        [f.strip().lower() for f in functions if f.strip()],
        usable_only,
        limit,
    )
    out = []
    for r in rows:
        p = _person(dict(r))
        out.append(
            {
                "domain": p.domain,
                "organisation": p.organisation_name,
                "name": p.name,
                "title": p.title,
                "function": p.function,
                "seniority": p.seniority,
                "email": p.email,
                "email_status": p.email_status,
                "email_provenance": p.email_provenance,
                "evidence_url": p.evidence_url,
                "last_seen_at": p.last_seen_at.isoformat() if p.last_seen_at else "",
            }
        )
    return out


__all__ = [
    "ADDRESS_RECHECK",
    "ORGANISATION_REFRESH",
    "PERSON_FRESH",
    "PERSON_RETENTION",
    "Person",
    "addresses_due",
    "export_rows",
    "forget",
    "get_organisation",
    "get_person",
    "get_state",
    "mark_verified",
    "name_key",
    "note_outcome",
    "opt_out",
    "organisations_due",
    "people_at",
    "people_without_address",
    "person_by_email",
    "purge_expired",
    "queued_count",
    "recent_ticks",
    "reconcile_page",
    "record_sighting",
    "record_tick",
    "seed_targets",
    "set_address",
    "set_state",
    "set_status",
    "stats",
    "upsert_organisation",
]
