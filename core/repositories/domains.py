"""What Okom knows about a mail domain, and about addresses it has written to.

Two tables, neither scoped to a workspace (see the migration for why):

- `domain_profiles`: the domain's mail provider, whether it accepts unknown recipients,
  and the address patterns its people have been reached at, with a count of distinct
  confirmed addresses per pattern. Learned once, read by every workspace.
- `address_outcomes`: delivered, bounced or replied, per address, stored under an HMAC
  of the address so the table cannot be read as a list.

The verifier consults both before it touches the network: a bounce on record is a "no"
that no probe can improve on, and two delivered addresses on `first.last` are a better
guide to the third person at the domain than any global statistic.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import structlog

from core import db
from core.mail.patterns import pattern_of, split_name
from core.providers.verify import DomainProfile
from core.security import address_fingerprint

log = structlog.get_logger(__name__)

# A profile older than this is resolved again: providers migrate, and a domain that was
# catch-all under Proofpoint may say no under Google Workspace next quarter.
PROFILE_TTL = timedelta(days=30)

# How long after acceptance a message with no bounce counts as delivered. Most mail
# systems bounce within minutes; the slow ones (queued retries, gateways that decide at
# delivery time) are inside a day. Three days is the figure send-and-watch verifiers use.
CONFIRMATION_WINDOW = timedelta(hours=72)

# Positive outcomes outrank each other in this order, and every one outranks a fresh
# "delivered" from the sweep: a reply is a person, and a bounce recorded after a send is
# newer truth than the send that preceded it.
_RANK = {"delivered": 1, "bounced": 2, "replied": 3}


# ── Profiles ────────────────────────────────────────────────────────────────


def _to_profile(row: dict[str, Any]) -> DomainProfile:
    patterns = row.get("patterns") or {}
    return DomainProfile(
        domain=str(row["domain"]),
        mx=[str(host) for host in (row.get("mx") or [])],
        catch_all=row.get("catch_all"),
        provider=str(row.get("provider") or "other"),
        negative_code=int(row.get("negative_code") or 0),
        patterns={str(k): int(v) for k, v in patterns.items()}
        if isinstance(patterns, dict)
        else {},
        probe_error=str(row.get("probe_error") or ""),
    )


async def get_profile(domain: str, *, max_age: timedelta = PROFILE_TTL) -> DomainProfile | None:
    """The stored profile, or None when there is none or it is older than `max_age`."""
    row = db.to_dict(
        await db.fetchrow("SELECT * FROM domain_profiles WHERE domain = $1", domain.strip().lower())
    )
    if row is None:
        return None
    resolved_at = row.get("resolved_at")
    if resolved_at is None or resolved_at < datetime.now(UTC) - max_age:
        # Keep the learned patterns even when the network facts are stale: they came from
        # deliveries, and a provider change does not un-deliver them.
        stale = _to_profile(row)
        stale.mx = []
        stale.catch_all = None
        return stale
    return _to_profile(row)


async def save_profile(profile: DomainProfile) -> None:
    """Upsert the network facts. Patterns are only ever changed by `record_outcome`."""
    now = datetime.now(UTC)
    await db.execute(
        """
        INSERT INTO domain_profiles
            (domain, provider, mx, catch_all, negative_code, resolved_at, probed_at,
             probe_error, updated_at)
        VALUES ($1, $2, $3::jsonb, $4, $5, $6, $7, $8, $6)
        ON CONFLICT (domain) DO UPDATE SET
            provider = EXCLUDED.provider,
            mx = EXCLUDED.mx,
            catch_all = COALESCE(EXCLUDED.catch_all, domain_profiles.catch_all),
            negative_code = CASE WHEN EXCLUDED.catch_all IS NULL
                                 THEN domain_profiles.negative_code
                                 ELSE EXCLUDED.negative_code END,
            resolved_at = EXCLUDED.resolved_at,
            probed_at = COALESCE(EXCLUDED.probed_at, domain_profiles.probed_at),
            probe_error = EXCLUDED.probe_error,
            updated_at = EXCLUDED.updated_at
        """,
        profile.domain.strip().lower(),
        profile.provider,
        list(profile.mx),
        profile.catch_all,
        profile.negative_code,
        now,
        now if profile.catch_all is not None else None,
        profile.probe_error,
    )


class ProfileStore:
    """The verifier's view of this repository: load and save, nothing else."""

    async def load(self, domain: str) -> DomainProfile | None:
        return await get_profile(domain)

    async def save(self, profile: DomainProfile) -> None:
        await save_profile(profile)


# ── Outcomes ────────────────────────────────────────────────────────────────


async def outcome_for(email: str) -> dict[str, Any] | None:
    """The recorded outcome for an address: {"outcome", "pattern", "seen_at"} or None."""
    if not email or "@" not in email:
        return None
    return db.to_dict(
        await db.fetchrow(
            "SELECT outcome, pattern, smtp_code, seen_at FROM address_outcomes"
            " WHERE fingerprint = $1",
            address_fingerprint(email),
        )
    )


async def record_outcome(
    email: str, outcome: str, *, pattern: str = "", smtp_code: int = 0
) -> bool:
    """Remember what happened to an address. Returns True when the row changed.

    A `delivered` from the sweep never overwrites a `bounced` or `replied` already on
    record; anything else overwrites what was there, because it is newer. When a
    positive outcome lands on an address for the first time and the pattern is known,
    the domain's pattern count goes up by one: distinct addresses, not sends.
    """
    address = email.strip().lower()
    if not address or "@" not in address or outcome not in _RANK:
        return False
    domain = address.rpartition("@")[2]
    fingerprint = address_fingerprint(address)

    # The directory keeps the address in clear for the people it names, so what a send
    # taught reaches it too: a delivery confirms the row, a bounce retires it.
    from core.repositories import directory as directory_repo

    try:
        await directory_repo.note_outcome(address, outcome, smtp_code=smtp_code)
    except Exception:  # noqa: BLE001 - the directory must never block an outcome record
        log.exception("domains.directory_note_failed", domain=domain)

    async with db.transaction() as conn:
        previous = await conn.fetchrow(
            "SELECT outcome, pattern FROM address_outcomes WHERE fingerprint = $1 FOR UPDATE",
            fingerprint,
        )
        if previous is not None and outcome == "delivered" and previous["outcome"] != "delivered":
            return False
        await conn.execute(
            """
            INSERT INTO address_outcomes (fingerprint, domain, outcome, pattern, smtp_code, seen_at)
            VALUES ($1, $2, $3, $4, $5, now())
            ON CONFLICT (fingerprint) DO UPDATE SET
                outcome = EXCLUDED.outcome,
                pattern = CASE WHEN EXCLUDED.pattern = '' THEN address_outcomes.pattern
                               ELSE EXCLUDED.pattern END,
                smtp_code = EXCLUDED.smtp_code,
                seen_at = now()
            """,
            fingerprint,
            domain,
            outcome,
            pattern,
            smtp_code,
        )
        was_positive = previous is not None and previous["outcome"] in ("delivered", "replied")
        if outcome in ("delivered", "replied") and pattern and not was_positive:
            await conn.execute(
                """
                INSERT INTO domain_profiles (domain, patterns)
                VALUES ($1, jsonb_build_object($2::text, 1))
                ON CONFLICT (domain) DO UPDATE SET
                    patterns = domain_profiles.patterns
                        || jsonb_build_object(
                            $2::text,
                            COALESCE((domain_profiles.patterns ->> $2)::int, 0) + 1),
                    updated_at = now()
                """,
                domain,
                pattern,
            )
        elif outcome == "bounced" and was_positive and previous is not None and previous["pattern"]:
            # The address stopped working: it no longer counts for its pattern.
            await conn.execute(
                """
                UPDATE domain_profiles
                SET patterns = domain_profiles.patterns
                        || jsonb_build_object(
                            $2::text,
                            GREATEST(COALESCE((domain_profiles.patterns ->> $2)::int, 0) - 1, 0)),
                    updated_at = now()
                WHERE domain = $1
                """,
                domain,
                str(previous["pattern"]),
            )
    return True


def pattern_for(lead: dict[str, Any] | None, email: str) -> str:
    """The pattern `email` follows for the lead's named contact, or "" when unknowable."""
    if not lead:
        return ""
    data = lead.get("data") or {}
    name = str(data.get("contact_name") or "")
    if not name:
        return ""
    first, last = split_name(name)
    if not first:
        return ""
    return pattern_of(email, first, last)


async def confirm_deliveries(*, window: timedelta = CONFIRMATION_WINDOW, limit: int = 500) -> int:
    """Turn sends that stayed unbounced for `window` into `delivered` outcomes.

    Reads outbound messages accepted before the window opened that nobody has confirmed
    yet, records the outcome (which will not overwrite a bounce that arrived since), and
    stamps the message so it is not read again. Runs from an hourly tick; `limit` keeps
    one tick bounded after a worker has been down.
    """
    cutoff = datetime.now(UTC) - window
    rows = await db.fetch(
        """
        SELECT m.id, m.to_email, m.lead_id, l.data AS lead_data
        FROM messages m
        LEFT JOIN leads l ON l.id = m.lead_id
        WHERE m.direction = 'outbound'
          AND m.status = 'sent'
          AND m.sent_at IS NOT NULL
          AND m.sent_at < $1
          AND m.delivery_confirmed_at IS NULL
        ORDER BY m.sent_at
        LIMIT $2
        """,
        cutoff,
        limit,
    )
    confirmed = 0
    for row in rows:
        address = str(row["to_email"] or "").strip().lower()
        if address and "@" in address:
            lead = {"data": row["lead_data"]} if row["lead_data"] is not None else None
            try:
                if await record_outcome(address, "delivered", pattern=pattern_for(lead, address)):
                    confirmed += 1
            except Exception:  # noqa: BLE001 - one bad row must not stop the sweep
                log.exception("domains.confirm_failed", message_id=str(row["id"]))
                continue
        await db.execute(
            "UPDATE messages SET delivery_confirmed_at = now() WHERE id = $1", row["id"]
        )
    return confirmed


__all__ = [
    "CONFIRMATION_WINDOW",
    "PROFILE_TTL",
    "ProfileStore",
    "confirm_deliveries",
    "get_profile",
    "outcome_for",
    "pattern_for",
    "record_outcome",
    "save_profile",
]
