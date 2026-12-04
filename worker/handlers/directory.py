"""The directory builder: a tick that never stops, never spends by default, and says so
when it is failing.

Every `DIRECTORY_TICK_SECONDS` (five minutes) the worker does a bounded amount of each of
these, in this order, and reschedules itself:

1. **Build** the companies queued with no `searched_at` (an operator's import, a
   target's discovery, a campaign that met the company): the finder's free sources, the
   mail server for the most senior people's addresses. `DIRECTORY_ORGANISATIONS_PER_TICK`
   of them.
2. **Discover** more companies for the enabled targets, round-robin: Wikidata's industry
   listing first (free, structured), then a search-and-read pass only when
   `DIRECTORY_USE_MODEL` allows a model to read the listing pages.
3. **Re-check** addresses last verified more than 90 days ago against the mail server.
4. **Re-sight** the companies whose sources last ran more than 120 days ago, so a new
   CEO is noticed, and mark the people a leadership page no longer names.
5. **Purge** people nobody has re-confirmed within the retention period.

It starts itself. `ensure_directory_scheduled` runs at worker boot and as an upkeep hook:
it seeds `directory_targets` from `core/osint/targets.py` the first time (and only the
first time, so an operator's deletions stand), and queues a tick whenever none is pending.
The tick reschedules in `finally`, so a crash does not end the loop.

It reports on itself. Every tick writes a `directory_ticks` row with what it did and every
error it swallowed. When `FAILING_TICKS` ticks in a row made no progress while work was
queued, or crashed outright, the operators (`ADMIN_EMAILS`) get one email through Brevo
with the errors, and another when it recovers; `ALERT_COOLDOWN` keeps it to one mail per
incident rather than one per tick.

Vendor calls are metered under no workspace (`usage_events.workspace_id` NULL) so
`/admin/usage` can see what the directory costs the platform, which with the defaults is
nothing but page fetches.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from html import escape
from typing import Any
from urllib.parse import urlparse

import structlog

from core import db
from core.config import get_settings
from core.errors import ProviderError
from core.mail.transactional import Mailer, TransactionalEmail, default_mailer
from core.osint import finder
from core.osint.companies_house import CompaniesHouseProvider
from core.osint.organisations import discovery_queries, is_listing_host, organisations_from_page
from core.osint.targets import default_targets
from core.osint.wikidata import WikidataProvider
from core.providers.base import UsageContext
from core.providers.fetch import HttpFetchProvider
from core.providers.llm import default_llm
from core.providers.search import directory_search
from core.providers.verify import EmailVerifier
from core.queue import queue
from core.queue.queue import Job
from core.queue.worker import handler
from core.repositories import directory as directory_repo
from core.repositories import domains as domains_repo

log = structlog.get_logger(__name__)

TICK = "directory.build"
# The platform's own usage context: no workspace, no campaign.
PLATFORM_USAGE = UsageContext(workspace_id="", campaign_id=None, node_id="directory")
WIKIDATA_PAGE = 40
LISTING_PAGES_PER_TICK = 3
# How many consecutive ticks may fail before the operators hear about it: three is a
# quarter of an hour, long enough to outlast one bad DNS answer or a vendor's hiccup.
FAILING_TICKS = 3
ALERT_COOLDOWN = timedelta(hours=6)
STATE_ALERT = "alert"
STATE_SEEDED = "targets_seeded"

# Set in tests to capture what would have been mailed. None means `default_mailer()`.
mailer_override: Mailer | None = None


@dataclass(slots=True)
class TickReport:
    """What one tick did and what went wrong while it did it."""

    built: int = 0
    discovered: int = 0
    rechecked: int = 0
    refreshed: int = 0
    purged: int = 0
    queued: int = 0
    crashed: bool = False
    errors: list[dict[str, str]] = field(default_factory=list)

    def error(self, where: str, exc: BaseException, **context: str) -> None:
        self.errors.append(
            {"where": where, "error": f"{type(exc).__name__}: {exc}"[:400], **context}
        )

    @property
    def progress(self) -> int:
        return self.built + self.discovered + self.rechecked + self.refreshed

    @property
    def failed(self) -> bool:
        """A tick that crashed, or that had work and errors and achieved nothing."""
        return self.crashed or (self.queued > 0 and self.progress == 0 and bool(self.errors))

    def counts(self) -> dict[str, int]:
        return {
            "built": self.built,
            "discovered": self.discovered,
            "rechecked": self.rechecked,
            "refreshed": self.refreshed,
            "purged": self.purged,
        }


def platform_tools(*, use_model: bool | None = None) -> finder.Tools:
    """The finder's dependencies as the builder has them: free unless configured otherwise."""
    settings = get_settings()
    if use_model is None:
        use_model = settings.directory_use_model
    host = urlparse(settings.public_url).hostname or "okom.ai"
    verifier = EmailVerifier(
        helo_host=host,
        mail_from=settings.mail_from_email or f"verify@{host}",
        store=domains_repo.ProfileStore(),
        outcomes=domains_repo.outcome_for,
    )
    return finder.Tools(
        usage=PLATFORM_USAGE,
        fetcher=HttpFetchProvider(),
        verifier=verifier,
        search=directory_search(),
        llm=default_llm() if use_model else None,
        contacts=None,
        wikidata=WikidataProvider(),
        companies_house=(
            CompaniesHouseProvider(settings.companies_house_api_key)
            if settings.companies_house_api_key
            else None
        ),
    )


async def build_queued(tools: finder.Tools, *, limit: int, report: TickReport | None = None) -> int:
    """Run the sources for companies never searched. Returns how many."""
    settings = get_settings()
    report = report or TickReport()
    orgs = await directory_repo.organisations_due(never_searched=True, limit=limit)
    done = 0
    for org in orgs:
        roles = await _roles_for(org)
        try:
            built = await finder.build_organisation(
                tools,
                domain=str(org["domain"]),
                company=str(org.get("name") or ""),
                roles=roles,
                use_model=settings.directory_use_model,
                use_vendor=False,
            )
        except Exception as exc:  # noqa: BLE001 - one company must not stop the tick
            log.exception("directory.build_failed", domain=org["domain"])
            report.error("build", exc, domain=str(org["domain"]))
            # Stamp it so the tick moves on; the refresh pass will return to it.
            await directory_repo.upsert_organisation(str(org["domain"]), searched=True)
            continue
        for problem in built.problems:
            report.error("build.source", RuntimeError(problem), domain=built.domain)
        # A company whose site could not be read and that no source named anyone for
        # was not built; it was skipped, and the tick says so rather than counting it.
        if not built.people and not built.reachable:
            continue
        done += 1
        log.info(
            "directory.built",
            domain=built.domain,
            people=len(built.people),
            addresses=built.addresses_found,
            sources=built.sources_used,
            problems=built.problems,
        )
    report.built += done
    return done


async def _roles_for(org: dict[str, Any]) -> list[str]:
    """The roles the targets that cover this company's industries asked for."""
    industries = list(org.get("industries") or [])
    if not industries:
        return list(finder.DEFAULT_ROLES)
    rows = await db.fetch(
        "SELECT roles FROM directory_targets WHERE enabled AND lower(industry) = ANY($1::text[])",
        [i.lower() for i in industries],
    )
    roles: list[str] = []
    for row in rows:
        for role in row["roles"] or []:
            if role not in roles:
                roles.append(str(role))
    return roles or list(finder.DEFAULT_ROLES)


async def discover(tools: finder.Tools, report: TickReport | None = None) -> int:
    """Queue new companies for the target least recently run. Returns how many."""
    settings = get_settings()
    report = report or TickReport()
    target = db.to_dict(
        await db.fetchrow(
            """
            SELECT * FROM directory_targets
            WHERE enabled AND discovered < max_companies
            ORDER BY last_run_at NULLS FIRST LIMIT 1
            """
        )
    )
    if target is None:
        return 0
    cursor = dict(target.get("cursor") or {})
    industry = str(target["industry"])
    location = str(target.get("location") or "")
    tags = (industry,)
    added = 0

    # 1. Wikidata, paged until it runs dry.
    if not cursor.get("wikidata_done") and tools.wikidata is not None:
        offset = int(cursor.get("wikidata_offset") or 0)
        try:
            companies = await tools.wikidata.companies(
                tools.usage, industry=industry, country=location, limit=WIKIDATA_PAGE, offset=offset
            )
        except ProviderError as exc:
            log.info("directory.wikidata_failed", industry=industry, error=str(exc))
            report.error("discover.wikidata", exc, industry=industry, location=location)
            companies = None
        if companies is not None:
            for domain, name in companies:
                if await directory_repo.get_organisation(domain) is None:
                    added += 1
                await directory_repo.upsert_organisation(
                    domain, name=name, industries=tags, country=location
                )
            if len(companies) < WIKIDATA_PAGE:
                cursor["wikidata_done"] = True
            cursor["wikidata_offset"] = offset + len(companies)

    # 2. Search listings, one page a query, only with a model to read them.
    elif tools.search is not None and tools.llm is not None and settings.directory_use_model:
        queries = discovery_queries(industry, location)
        q_index = int(cursor.get("query_index") or 0)
        if q_index < len(queries):
            try:
                results = await tools.search.search(tools.usage, queries[q_index], max_results=8)
            except ProviderError as exc:
                log.info("directory.search_failed", industry=industry, error=str(exc))
                report.error("discover.search", exc, industry=industry, location=location)
                results = []
            read = 0
            for result in results:
                if read >= LISTING_PAGES_PER_TICK:
                    break
                url = str(result.url or "")
                if not url or url in (cursor.get("read_urls") or []):
                    continue
                try:
                    page = await tools.fetcher.fetch(tools.usage, url)
                except ProviderError:
                    continue
                read += 1
                cursor.setdefault("read_urls", []).append(url)
                cursor["read_urls"] = cursor["read_urls"][-200:]
                # A listing site is read for the companies it lists; a company's own
                # site that came up for the query is itself the company.
                if not is_listing_host(url):
                    from core.nodes.handlers import organisation_domain

                    own = organisation_domain(url)
                    if own and await directory_repo.get_organisation(own) is None:
                        added += 1
                        await directory_repo.upsert_organisation(
                            own,
                            name=str(result.title or "")[:120],
                            industries=tags,
                            country=location,
                        )
                for org in await organisations_from_page(tools.llm, tools.usage, page):
                    if await directory_repo.get_organisation(org["domain"]) is None:
                        added += 1
                    await directory_repo.upsert_organisation(
                        org["domain"], name=org["name"], industries=tags, country=location
                    )
            cursor["query_index"] = q_index + 1
        else:
            cursor["search_done"] = True

    await db.execute(
        """
        UPDATE directory_targets
        SET cursor = $2::jsonb, discovered = discovered + $3, last_run_at = now()
        WHERE id = $1
        """,
        target["id"],
        cursor,
        added,
    )
    if added:
        log.info("directory.discovered", industry=industry, location=location, companies=added)
    report.discovered += added
    return added


async def recheck_addresses(
    tools: finder.Tools, *, limit: int, report: TickReport | None = None
) -> int:
    """Ask the mail server again about addresses last checked over 90 days ago."""
    report = report or TickReport()
    people = await directory_repo.addresses_due(limit=limit)
    checked = 0
    for person in people:
        try:
            verdict = await tools.verifier.verify(person.email)
        except Exception as exc:  # noqa: BLE001
            log.info("directory.recheck_failed", email_domain=person.domain, error=str(exc))
            report.error("recheck", exc, domain=person.domain)
            continue
        status = verdict.status
        # A server that will not say is not a demotion: keep what a delivery taught.
        if status == "unverified" and person.email_status in ("valid", "probable"):
            status = person.email_status
        await directory_repo.mark_verified(person.id, status, reason=verdict.reason)
        checked += 1
    report.rechecked += checked
    return checked


async def refresh_stale(
    tools: finder.Tools, *, limit: int, report: TickReport | None = None
) -> int:
    """Run the sources again for companies last searched over 120 days ago."""
    settings = get_settings()
    report = report or TickReport()
    orgs = await directory_repo.organisations_due(never_searched=False, limit=limit)
    done = 0
    for org in orgs:
        try:
            built = await finder.build_organisation(
                tools,
                domain=str(org["domain"]),
                company=str(org.get("name") or ""),
                roles=await _roles_for(org),
                use_model=settings.directory_use_model,
                use_vendor=False,
                find_addresses=True,
            )
            for problem in built.problems:
                report.error("refresh.source", RuntimeError(problem), domain=built.domain)
            if built.people or built.reachable:
                done += 1
        except Exception as exc:  # noqa: BLE001
            log.exception("directory.refresh_failed", domain=org["domain"])
            report.error("refresh", exc, domain=str(org["domain"]))
            await directory_repo.upsert_organisation(str(org["domain"]), searched=True)
    report.refreshed += done
    return done


async def run_once(tools: finder.Tools | None = None, *, record: bool = True) -> TickReport:
    """One tick's worth of work, recorded. The CLI calls this too."""
    settings = get_settings()
    report = TickReport()
    started = time.monotonic()
    try:
        tools = tools or platform_tools()
        report.queued = await directory_repo.queued_count()
        per_tick = max(1, settings.directory_organisations_per_tick)
        built = await build_queued(tools, limit=per_tick, report=report)
        if built < per_tick:
            await discover(tools, report)
        await recheck_addresses(
            tools, limit=max(0, settings.directory_rechecks_per_tick), report=report
        )
        if built < per_tick:
            await refresh_stale(tools, limit=max(1, per_tick // 2), report=report)
        report.purged = await directory_repo.purge_expired()
    except Exception as exc:  # noqa: BLE001 - recorded, alerted on, and the loop goes on
        log.exception("directory.tick_crashed")
        report.crashed = True
        report.error("tick", exc)
    if record:
        try:
            await directory_repo.record_tick(
                duration_ms=int((time.monotonic() - started) * 1000),
                **report.counts(),
                queued=report.queued,
                errors=report.errors,
                crashed=report.crashed,
            )
            await check_health()
        except Exception:  # noqa: BLE001 - the record must never break the tick
            log.exception("directory.tick_record_failed")
    return report


# ── Telling someone ─────────────────────────────────────────────────────────


def _mailer() -> Mailer:
    return mailer_override or default_mailer()


async def check_health(*, now: datetime | None = None) -> str:
    """Mail the operators when the last `FAILING_TICKS` ticks all failed, once per
    incident, and once more when a tick succeeds again. Returns what was sent:
    "failing", "recovered" or ""."""
    now = now or datetime.now(UTC)
    recent = await directory_repo.recent_ticks(limit=FAILING_TICKS)
    state = await directory_repo.get_state(STATE_ALERT)
    open_incident = bool(state.get("open"))
    failing = len(recent) >= FAILING_TICKS and all(_tick_failed(t) for t in recent)

    if failing:
        last_sent = state.get("sent_at")
        sent_at = datetime.fromisoformat(last_sent) if last_sent else None
        if open_incident and sent_at is not None and now - sent_at < ALERT_COOLDOWN:
            return ""
        errors = _summarise_errors(recent)
        await _notify(
            "The directory builder is failing",
            _failing_body(recent, errors),
            errors=errors,
        )
        await directory_repo.set_state(
            STATE_ALERT, {"open": True, "sent_at": now.isoformat(), "errors": errors[:10]}
        )
        return "failing"

    if open_incident and recent and not _tick_failed(recent[0]):
        await _notify("The directory builder recovered", _recovered_body(recent[0]), errors=[])
        await directory_repo.set_state(
            STATE_ALERT,
            {"open": False, "sent_at": now.isoformat(), "recovered_at": now.isoformat()},
        )
        return "recovered"
    return ""


def _tick_failed(tick: dict[str, Any]) -> bool:
    progress = sum(int(tick.get(k) or 0) for k in ("built", "discovered", "rechecked", "refreshed"))
    errors = tick.get("errors") or []
    return bool(tick.get("crashed")) or (
        int(tick.get("queued") or 0) > 0 and progress == 0 and bool(errors)
    )


def _summarise_errors(ticks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Distinct errors across the ticks, most frequent first, with one example each."""
    seen: dict[str, dict[str, Any]] = {}
    for tick in ticks:
        for item in tick.get("errors") or []:
            key = f"{item.get('where')}|{item.get('error')}"
            entry = seen.setdefault(
                key,
                {
                    "where": item.get("where", ""),
                    "error": item.get("error", ""),
                    "example": item.get("domain") or item.get("industry") or "",
                    "count": 0,
                },
            )
            entry["count"] += 1
    return sorted(seen.values(), key=lambda e: -e["count"])


def _failing_body(ticks: list[dict[str, Any]], errors: list[dict[str, Any]]) -> str:
    newest = ticks[0]
    lines = [
        f"<p>The directory builder on {escape(get_settings().public_url)} has failed its last "
        f"{len(ticks)} ticks (since {escape(str(ticks[-1].get('ran_at')))} UTC). "
        f"{int(newest.get('queued') or 0)} companies are queued and nothing is being built.</p>",
        "<p>What it saw, most frequent first:</p><ul>",
    ]
    for item in errors[:10]:
        example = f" (e.g. {escape(str(item['example']))})" if item["example"] else ""
        lines.append(
            f"<li><b>{escape(str(item['where']))}</b> ×{item['count']}: "
            f"{escape(str(item['error']))}{example}</li>"
        )
    if not errors:
        lines.append("<li>No error was recorded; the tick itself is crashing before any work.</li>")
    lines.append("</ul>")
    lines.append(
        "<p>Where to look: the worker's logs for <code>directory.tick_crashed</code> or "
        "<code>directory.build_failed</code>; <code>python scripts/directory.py stats</code> "
        "inside the worker container for the last ticks; DNS and outbound port 25 if every "
        "error is a verifier timeout; the search key if every error names a search engine. "
        "This mail repeats at most every six hours while the failure lasts, and once more "
        "when a tick succeeds again.</p>"
    )
    return "\n".join(lines)


def _recovered_body(tick: dict[str, Any]) -> str:
    return (
        f"<p>The directory builder on {escape(get_settings().public_url)} ran a successful tick "
        f"at {escape(str(tick.get('ran_at')))} UTC: built {int(tick.get('built') or 0)}, "
        f"discovered {int(tick.get('discovered') or 0)}, re-checked "
        f"{int(tick.get('rechecked') or 0)}. Nothing further is needed.</p>"
    )


async def _notify(subject: str, body_html: str, *, errors: list[dict[str, Any]]) -> None:
    """One mail per operator. With no Brevo key or no operators, the log is the alert."""
    settings = get_settings()
    recipients = settings.admin_email_list
    log.error("directory.health", subject=subject, recipients=len(recipients), errors=errors[:5])
    if not recipients:
        return
    mailer = _mailer()
    for address in recipients:
        try:
            await mailer.send(
                TransactionalEmail(
                    to_email=address, subject=f"[Okom] {subject}", body_html=body_html
                )
            )
        except ProviderError as exc:
            log.warning("directory.health_mail_failed", to=address, error=str(exc))


# ── Starting itself ─────────────────────────────────────────────────────────


async def seed_default_targets() -> int:
    """Give the builder its first list of industries, once per database.

    Seeded only while no target has ever been seeded, so an operator who disables or
    deletes a target is not overruled at the next restart. Returns how many were added.
    """
    if (await directory_repo.get_state(STATE_SEEDED)).get("done"):
        return 0
    added = await directory_repo.seed_targets(default_targets())
    await directory_repo.set_state(
        STATE_SEEDED, {"done": True, "at": datetime.now(UTC).isoformat(), "added": added}
    )
    if added:
        log.info("directory.targets_seeded", targets=added)
    return added


@handler(TICK)
async def directory_tick(job: Job) -> dict[str, object]:
    settings = get_settings()
    if not settings.directory_enabled:
        return {"skipped": True}
    try:
        report = await run_once()
    finally:
        await _schedule_next_tick(max(30, settings.directory_tick_seconds))
    done = report.counts()
    if any(done.values()) or report.errors:
        log.info("directory.tick", **done, errors=len(report.errors), crashed=report.crashed)
    return {**done, "errors": len(report.errors), "crashed": report.crashed}


async def _schedule_next_tick(delay_seconds: float) -> None:
    due = datetime.now(UTC) + timedelta(seconds=delay_seconds)
    bucket = int(due.timestamp() // 60)
    await queue.enqueue(TICK, {}, run_at=due, dedupe_key=f"{TICK}:{bucket}")


async def ensure_directory_scheduled() -> None:
    """Keep the loop alive across restarts and lost ticks, and seed it the first time."""
    if not get_settings().directory_enabled:
        return
    try:
        await seed_default_targets()
    except Exception:  # noqa: BLE001 - seeding must not stop the worker from starting
        log.exception("directory.seed_failed")
    pending = await db.fetchval(
        "SELECT count(*) FROM jobs WHERE kind = $1 AND status IN ('pending', 'running')", TICK
    )
    if int(pending or 0) == 0:
        await _schedule_next_tick(10)


__all__ = [
    "ALERT_COOLDOWN",
    "FAILING_TICKS",
    "TICK",
    "TickReport",
    "build_queued",
    "check_health",
    "directory_tick",
    "discover",
    "ensure_directory_scheduled",
    "platform_tools",
    "recheck_addresses",
    "refresh_stale",
    "run_once",
    "seed_default_targets",
]
