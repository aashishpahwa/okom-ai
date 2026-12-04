"""Email verification without a vendor, and the address patterns a named person uses.

A verification vendor answers one question: will this mailbox take mail? Most of that
answer is available to anyone who asks the network directly. This does what the vendors
do, in order of cost:

  0. what Okom already knows: an address that bounced is a no, an address that
     delivered or replied is a yes, and neither needs the network again;
  1. syntax, and a short list of throwaway domains;
  2. the domain's mail servers, over DNS-over-HTTPS (no resolver library, works from a
     container with a restricted resolver), and which provider runs them;
  3. an SMTP conversation with the best mail server up to RCPT TO, which is where a
     server says whether the mailbox exists, plus a second RCPT to a random mailbox to
     tell an accept-all domain from a confirmed one.

Nothing is sent: the conversation stops before DATA. Step 3 needs outbound port 25,
which some hosts block; when it cannot be completed the result says so (`unverified`,
with the mail servers found) rather than guessing, and the node that called decides
what an unprobed-but-real domain is worth.

An accept-all domain is the case that decides whether a finder is honest. Its server
says yes to every address, so a yes there is not evidence and the result is `probable`,
never `valid`: about a third of business domains behave this way, and a product that
calls them valid ships the bounces. What lifts an address on such a domain is evidence
from outside the conversation: a delivery on record, or a pattern the domain's own
delivered addresses have confirmed. Both come from `domain_profiles` and
`address_outcomes`, fed by every send Okom makes (docs/EMAIL_FINDING.md).

The same SMTP probe is what makes a guessed address safe to use: `candidate_addresses`
lists the patterns companies actually use for a first and last name, a pattern the
server accepts on a domain that rejects random mailboxes is a verified address, and the
patterns a domain has delivered on go first.
"""

from __future__ import annotations

import asyncio
import re
import secrets
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx
import structlog

from core.mail.patterns import candidate_addresses, pattern_of, slug, split_name

log = structlog.get_logger(__name__)

DOH_ENDPOINTS = (
    "https://cloudflare-dns.com/dns-query",
    "https://dns.google/resolve",
)
SMTP_PORT = 25
DEFAULT_TIMEOUT = 8.0

# Enough for the accept-all check to be meaningful; nobody has this mailbox.
_RANDOM_LOCAL_PREFIX = "okom-probe-"

# Distinct delivered addresses on one pattern before the pattern is trusted on a domain
# whose server cannot confirm it. Two is what the vendors call a confirmed pattern.
LEARNED_PATTERN_MIN_SAMPLES = 2

_SYNTAX = re.compile(r"^[A-Za-z0-9._%+\-']{1,64}@(?:[A-Za-z0-9\-]+\.)+[A-Za-z]{2,}$")

# Role mailboxes are real and often the right target for a cold email; they are flagged,
# not rejected, so a campaign can prefer a person when it has one.
ROLE_MAILBOXES = frozenset(
    {
        "info",
        "hello",
        "contact",
        "sales",
        "support",
        "admin",
        "office",
        "team",
        "hr",
        "careers",
        "jobs",
        "marketing",
        "press",
        "media",
        "enquiries",
        "inquiries",
        "help",
        "billing",
        "accounts",
        "noreply",
        "no-reply",
        "webmaster",
        "postmaster",
        "abuse",
    }
)

DISPOSABLE_DOMAINS = frozenset(
    {
        "mailinator.com",
        "guerrillamail.com",
        "10minutemail.com",
        "tempmail.com",
        "temp-mail.org",
        "yopmail.com",
        "trashmail.com",
        "sharklasers.com",
        "getnada.com",
        "dispostable.com",
        "maildrop.cc",
        "throwawaymail.com",
        "fakeinbox.com",
        "mohmal.com",
    }
)

# Who runs the domain's mail, from the MX hostname. The provider decides what a RCPT TO
# answer is worth: Google Workspace and Zoho refuse unknown mailboxes by default,
# Microsoft 365 does so under Directory Based Edge Blocking (550 5.4.1), and the
# security gateways usually accept everything at the edge and decide later.
MX_PROVIDERS: tuple[tuple[str, str], ...] = (
    ("aspmx.l.google.com", "google"),
    ("googlemail.com", "google"),
    ("google.com", "google"),
    ("mail.protection.outlook.com", "microsoft"),
    ("outlook.com", "microsoft"),
    ("pphosted.com", "proofpoint"),
    ("ppe-hosted.com", "proofpoint"),
    ("mimecast.com", "mimecast"),
    ("mimecast-offshore.com", "mimecast"),
    ("barracudanetworks.com", "barracuda"),
    ("iphmx.com", "ironport"),
    ("zoho.com", "zoho"),
    ("zoho.eu", "zoho"),
    ("zoho.in", "zoho"),
)


def provider_from_mx(hosts: list[str]) -> str:
    """google | microsoft | proofpoint | mimecast | barracuda | ironport | zoho | other | none."""
    if not hosts:
        return "none"
    for host in hosts:
        lowered = host.lower().rstrip(".")
        for suffix, name in MX_PROVIDERS:
            if lowered == suffix or lowered.endswith("." + suffix):
                return name
    return "other"


@dataclass(slots=True)
class Verification:
    """What is known about one address after asking what Okom knows, then the network."""

    email: str
    # valid | probable | invalid | unverified. `probable` means the domain's server
    # accepts every address, so its yes is not evidence, and something else (a learned
    # pattern, or nothing more than the server's yes) stands behind the address.
    # `unverified` means the mail server could not be asked, never that the address
    # looked wrong.
    status: str
    reason: str
    # history | syntax | dns | smtp: the deepest check that produced the answer.
    method: str
    catch_all: bool = False
    role: bool = False
    disposable: bool = False
    mx: str = ""
    smtp_code: int = 0
    # The name pattern the address follows, when it was built from one.
    pattern: str = ""

    def as_lead_fields(self) -> dict[str, Any]:
        fields = {
            "email_status": self.status,
            "email_verification_method": self.method,
            "email_verification_reason": self.reason,
            "email_catch_all": self.catch_all,
            "email_role_address": self.role,
        }
        if self.pattern:
            fields["email_pattern"] = self.pattern
        return fields


@dataclass(slots=True)
class Probe:
    """One RCPT TO answer: accepted, rejected, or the server would not say."""

    accepted: bool | None
    code: int = 0
    message: str = ""


@dataclass(slots=True)
class DomainProfile:
    domain: str
    mx: list[str] = field(default_factory=list)
    # None until an accept-all probe has been possible.
    catch_all: bool | None = None
    reachable: bool | None = None
    provider: str = "other"
    # What the random-mailbox probe answered, e.g. 550 on a domain that says no.
    negative_code: int = 0
    # pattern -> distinct addresses that delivered or replied on it.
    patterns: dict[str, int] = field(default_factory=dict)
    probe_error: str = ""

    def learned_patterns(self, minimum: int = LEARNED_PATTERN_MIN_SAMPLES) -> list[str]:
        """Patterns this domain has delivered on, best evidenced first."""
        return [
            name
            for name, count in sorted(self.patterns.items(), key=lambda item: -item[1])
            if count >= minimum
        ]


class ProfileStore(Protocol):
    """Where profiles persist between runs. `core.repositories.domains` is the real one."""

    async def load(self, domain: str) -> DomainProfile | None: ...

    async def save(self, profile: DomainProfile) -> None: ...


Resolver = Callable[[str, str], Awaitable[list[str]]]
Prober = Callable[[str, str, str], Awaitable[Probe]]
# email -> {"outcome": delivered|bounced|replied, ...} or None.
OutcomeLookup = Callable[[str], Awaitable[dict[str, Any] | None]]


class EmailVerifier:
    """Verify addresses and guessed patterns by asking DNS and the mail server.

    `resolver` and `prober` are injectable so the decision logic can be tested without a
    network; the defaults talk to DNS-over-HTTPS and port 25. `store` and `outcomes` are
    injectable for the same reason: without them the verifier still works, it just
    starts every run knowing nothing.
    """

    name = "okom-verify"

    def __init__(
        self,
        *,
        helo_host: str = "okom.ai",
        mail_from: str = "verify@okom.ai",
        timeout: float = DEFAULT_TIMEOUT,
        smtp: bool = True,
        resolver: Resolver | None = None,
        prober: Prober | None = None,
        store: ProfileStore | None = None,
        outcomes: OutcomeLookup | None = None,
    ) -> None:
        self.helo_host = helo_host
        self.mail_from = mail_from
        self.timeout = timeout
        self.smtp = smtp
        self._resolve = resolver or self._resolve_doh
        self._probe = prober or self._probe_smtp
        self._store = store
        self._outcomes = outcomes
        self._profiles: dict[str, DomainProfile] = {}
        # Consecutive mail servers that could not be reached at all. A host with outbound
        # port 25 closed would otherwise spend a timeout per address; after a few, the
        # port is taken as closed for the rest of this verifier's life.
        self._unreachable_streak = 0
        self.port_closed = False

    # ── Public ──

    async def verify(self, email: str) -> Verification:
        address = (email or "").strip().lower()
        local, _, domain = address.rpartition("@")
        role = local in ROLE_MAILBOXES

        if not address or not _SYNTAX.match(address) or ".." in address:
            return Verification(address, "invalid", "malformed_address", "syntax", role=role)
        if domain in DISPOSABLE_DOMAINS:
            return Verification(
                address, "invalid", "disposable_domain", "syntax", role=role, disposable=True
            )

        remembered = await self._remembered(address, role=role)
        if remembered is not None:
            return remembered

        profile = await self.profile(domain)
        if not profile.mx:
            return Verification(address, "invalid", "no_mail_server", "dns", role=role)
        if not self.smtp:
            return Verification(
                address,
                "unverified",
                "mail_server_found_not_probed",
                "dns",
                role=role,
                mx=profile.mx[0],
            )
        if profile.catch_all is True:
            # Known to say yes to everything: asking about this mailbox proves nothing.
            return Verification(
                address,
                "probable",
                "accept_all_domain",
                "smtp",
                catch_all=True,
                role=role,
                mx=profile.mx[0],
            )

        probe = await self._ask(profile.mx[0], address)
        if probe.accepted is None:
            profile.reachable = False
            return Verification(
                address,
                "unverified",
                "greylisted" if probe.code in (450, 451, 452) else "mail_server_did_not_answer",
                "dns",
                role=role,
                mx=profile.mx[0],
                smtp_code=probe.code,
            )
        profile.reachable = True
        if not probe.accepted:
            return Verification(
                address,
                "invalid",
                "mailbox_rejected",
                "smtp",
                role=role,
                mx=profile.mx[0],
                smtp_code=probe.code,
            )

        catch_all = await self.is_catch_all(profile)
        if catch_all is None:
            # The mailbox said yes and the random one would not say: a yes of unknown worth.
            return Verification(
                address,
                "probable",
                "mailbox_accepted_accept_all_unknown",
                "smtp",
                role=role,
                mx=profile.mx[0],
                smtp_code=probe.code,
            )
        if catch_all:
            return Verification(
                address,
                "probable",
                "accept_all_domain",
                "smtp",
                catch_all=True,
                role=role,
                mx=profile.mx[0],
                smtp_code=probe.code,
            )
        return Verification(
            address,
            "valid",
            "mailbox_confirmed",
            "smtp",
            role=role,
            mx=profile.mx[0],
            smtp_code=probe.code,
        )

    async def find_pattern(
        self, first: str, last: str, domain: str, *, limit: int = 6
    ) -> Verification | None:
        """The address for this person that the mail server, or the record, confirms.

        On a domain that rejects unknown mailboxes the answer is the first candidate the
        server accepts, in the order the domain's own deliveries suggest and then the
        global prior. On an accept-all domain the server confirms nothing, so the answer
        is `probable` on the domain's best learned pattern, and None when the domain has
        not taught us one: a guess with nothing behind it is not a result.
        """
        domain = domain.strip().lower()
        profile = await self.profile(domain)
        if not profile.mx:
            return None
        preferred = profile.learned_patterns()
        candidates = candidate_addresses(first, last, domain, preferred=preferred)[:limit]
        if not candidates:
            return None

        # A delivery on record beats every probe, and a bounce on record rules a
        # candidate out before one is spent on it.
        untried: list[str] = []
        for candidate in candidates:
            remembered = await self._remembered(candidate)
            if remembered is None:
                untried.append(candidate)
            elif remembered.status == "valid":
                remembered.pattern = pattern_of(candidate, first, last)
                return remembered

        if not self.smtp or not untried:
            return None
        catch_all = await self.is_catch_all(profile)
        if catch_all is None:
            return None
        if catch_all:
            if not preferred:
                return None
            best = untried[0]
            return Verification(
                best,
                "probable",
                "learned_pattern",
                "smtp",
                catch_all=True,
                mx=profile.mx[0],
                pattern=pattern_of(best, first, last),
            )
        for candidate in untried:
            probe = await self._ask(profile.mx[0], candidate)
            if probe.accepted is None:
                return None
            if probe.accepted:
                return Verification(
                    candidate,
                    "valid",
                    "pattern_confirmed",
                    "smtp",
                    mx=profile.mx[0],
                    smtp_code=probe.code,
                    pattern=pattern_of(candidate, first, last),
                )
        return None

    async def profile(self, domain: str) -> DomainProfile:
        """Mail servers and provider for a domain, from the store or DNS, once per verifier."""
        domain = domain.strip().lower().rstrip(".")
        cached = self._profiles.get(domain)
        if cached is not None:
            return cached

        stored: DomainProfile | None = None
        if self._store is not None:
            try:
                stored = await self._store.load(domain)
            except Exception as exc:  # noqa: BLE001 - a store failure is a slow start, not a crash
                log.info("verify.store_load_failed", domain=domain, error=str(exc))
        if stored is not None and stored.mx:
            self._profiles[domain] = stored
            return stored

        # A stale record keeps its learned patterns; only the network facts are redone.
        profile = stored or DomainProfile(domain=domain)
        try:
            profile.mx = await self._resolve(domain, "MX")
            if not profile.mx and await self._resolve(domain, "A"):
                # No MX means "deliver to the host itself", which some small domains do.
                profile.mx = [domain]
        except Exception as exc:  # noqa: BLE001 - a resolver failure is an answer, not a crash
            log.info("verify.dns_failed", domain=domain, error=str(exc))
        profile.provider = provider_from_mx(profile.mx)
        self._profiles[domain] = profile
        await self._save(profile)
        return profile

    async def is_catch_all(self, profile: DomainProfile) -> bool | None:
        if profile.catch_all is not None:
            return profile.catch_all
        if not profile.mx or not self.smtp:
            return None
        random_address = f"{_RANDOM_LOCAL_PREFIX}{secrets.token_hex(6)}@{profile.domain}"
        probe = await self._ask(profile.mx[0], random_address)
        if probe.accepted is None:
            profile.probe_error = (probe.message or "no_answer")[:200]
            return None
        profile.catch_all = probe.accepted
        profile.negative_code = probe.code
        profile.probe_error = ""
        await self._save(profile)
        return profile.catch_all

    # ── Memory ──

    async def _remembered(self, address: str, *, role: bool = False) -> Verification | None:
        """A verdict from the outcome record, when there is one."""
        if self._outcomes is None:
            return None
        try:
            record = await self._outcomes(address)
        except Exception as exc:  # noqa: BLE001 - memory is a shortcut, not a dependency
            log.info("verify.outcome_lookup_failed", error=str(exc))
            return None
        if not record:
            return None
        outcome = str(record.get("outcome") or "")
        code = int(record.get("smtp_code") or 0)
        if outcome == "bounced":
            return Verification(
                address, "invalid", "bounced_before", "history", role=role, smtp_code=code
            )
        if outcome in ("delivered", "replied"):
            return Verification(address, "valid", f"{outcome}_before", "history", role=role)
        return None

    async def _save(self, profile: DomainProfile) -> None:
        if self._store is None:
            return
        try:
            await self._store.save(profile)
        except Exception as exc:  # noqa: BLE001 - not being able to remember is not a failure
            log.info("verify.store_save_failed", domain=profile.domain, error=str(exc))

    # ── Network ──

    UNREACHABLE_BEFORE_GIVING_UP = 3

    async def _ask(self, mx: str, rcpt: str) -> Probe:
        """One RCPT, unless this host has already shown it cannot reach port 25."""
        if self.port_closed:
            return Probe(None, 0, "port_25_closed")
        probe = await self._probe(mx, self.mail_from, rcpt)
        if probe.accepted is None and probe.code == 0:
            self._unreachable_streak += 1
            if self._unreachable_streak >= self.UNREACHABLE_BEFORE_GIVING_UP:
                self.port_closed = True
                log.warning("verify.port_25_closed", after=self._unreachable_streak)
        else:
            self._unreachable_streak = 0
        return probe

    async def _resolve_doh(self, domain: str, record: str) -> list[str]:
        """Resolve through DNS-over-HTTPS. Returns hosts, best priority first."""
        last_error: Exception | None = None
        for endpoint in DOH_ENDPOINTS:
            try:
                async with httpx.AsyncClient(timeout=self.timeout) as client:
                    response = await client.get(
                        endpoint,
                        params={"name": domain, "type": record},
                        headers={"accept": "application/dns-json"},
                    )
                response.raise_for_status()
                payload = response.json()
            except (httpx.HTTPError, ValueError) as exc:
                last_error = exc
                continue
            return parse_doh_answer(payload, record)
        if last_error is not None:
            raise last_error
        return []

    async def _probe_smtp(self, mx: str, mail_from: str, rcpt: str) -> Probe:
        """EHLO, MAIL FROM, RCPT TO, QUIT. Never DATA."""
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(mx, SMTP_PORT), timeout=self.timeout
            )
        except (TimeoutError, OSError) as exc:
            log.info("verify.smtp_unreachable", mx=mx, error=str(exc))
            return Probe(None, 0, "connect_failed")

        async def read() -> tuple[int, str]:
            lines: list[str] = []
            while True:
                raw = await asyncio.wait_for(reader.readline(), timeout=self.timeout)
                if not raw:
                    return 0, "\n".join(lines)
                line = raw.decode("utf-8", "replace").rstrip("\r\n")
                lines.append(line)
                if len(line) < 4 or line[3] != "-":
                    try:
                        return int(line[:3]), "\n".join(lines)
                    except ValueError:
                        return 0, "\n".join(lines)

        async def send(command: str) -> tuple[int, str]:
            writer.write((command + "\r\n").encode())
            await writer.drain()
            return await read()

        try:
            code, message = await read()
            if code != 220:
                return Probe(None, code, message)
            code, message = await send(f"EHLO {self.helo_host}")
            if code != 250:
                code, message = await send(f"HELO {self.helo_host}")
                if code != 250:
                    return Probe(None, code, message)
            code, message = await send(f"MAIL FROM:<{mail_from}>")
            if code != 250:
                return Probe(None, code, message)
            code, message = await send(f"RCPT TO:<{rcpt}>")
            return Probe(classify_rcpt(code, message), code, message)
        except (TimeoutError, OSError, UnicodeError) as exc:
            return Probe(None, 0, str(exc))
        finally:
            try:
                writer.write(b"QUIT\r\n")
                await writer.drain()
                writer.close()
            except Exception:  # noqa: BLE001 - the answer is already in hand
                pass


def classify_rcpt(code: int, message: str) -> bool | None:
    """250 means the mailbox will be taken; a 5xx that names the user means it will not.

    Anything else (greylisting, rate limits, policy refusals of the probe itself) is not
    evidence about the mailbox and must not be read as a rejection.
    """
    if code in (250, 251):
        return True
    if code in (550, 551, 553):
        return False
    if code in (450, 451, 452, 421):
        return None
    lowered = message.lower()
    if code >= 500 and any(
        hint in lowered
        for hint in ("user", "mailbox", "recipient", "unknown", "not exist", "no such", "invalid")
    ):
        return False
    return None


def parse_doh_answer(payload: dict[str, Any], record: str) -> list[str]:
    """Hosts from a dns-json answer, MX by priority, trailing dots removed."""
    wanted = {"MX": 15, "A": 1, "AAAA": 28}.get(record, -1)
    hosts: list[tuple[int, str]] = []
    for answer in payload.get("Answer") or []:
        if int(answer.get("type", -1)) != wanted:
            continue
        data = str(answer.get("data") or "").strip()
        if record == "MX":
            priority, _, host = data.partition(" ")
            host = host.strip().rstrip(".")
            if host:
                try:
                    hosts.append((int(priority), host))
                except ValueError:
                    hosts.append((999, host))
        elif data:
            hosts.append((0, data.rstrip(".")))
    hosts.sort(key=lambda item: item[0])
    # A null MX ("0 .") is an explicit "this domain takes no mail".
    return [host for _, host in hosts if host and host != "."]


# ── People ──────────────────────────────────────────────────────────────────

_TITLE_SPLIT = re.compile(r"\s+[-–—|]\s+|\s+at\s+|\s+@\s+", re.IGNORECASE)


@dataclass(slots=True)
class Person:
    name: str
    role: str
    source: str


def people_from_titles(results: list[tuple[str, str]], company: str) -> list[Person]:
    """Named people from search result titles like "Priya Sharma - Head of L&D - Acme".

    Profile pages on professional networks title themselves this way, so a plain web
    search for a company and a role surfaces names without any vendor. The company must
    appear in the title, or the result is about someone else's employer.
    """
    needle = slug(company)[:12]
    people: list[Person] = []
    seen: set[str] = set()
    for title, url in results:
        clean = re.sub(r"\s*\|\s*LinkedIn.*$", "", title, flags=re.IGNORECASE).strip()
        parts = [p.strip() for p in _TITLE_SPLIT.split(clean) if p.strip()]
        if len(parts) < 2:
            continue
        name, role = parts[0], parts[1]
        haystack = slug(clean)
        if needle and needle not in haystack:
            continue
        first, last = split_name(name)
        if not first or not last or len(name) > 60:
            continue
        key = f"{first}.{last}"
        if key in seen:
            continue
        seen.add(key)
        people.append(Person(name=name, role=role[:120], source=url))
    return people


__all__ = [
    "DISPOSABLE_DOMAINS",
    "LEARNED_PATTERN_MIN_SAMPLES",
    "MX_PROVIDERS",
    "DomainProfile",
    "EmailVerifier",
    "Person",
    "Probe",
    "ProfileStore",
    "ROLE_MAILBOXES",
    "Verification",
    "candidate_addresses",
    "classify_rcpt",
    "parse_doh_answer",
    "pattern_of",
    "people_from_titles",
    "provider_from_mx",
    "split_name",
]
