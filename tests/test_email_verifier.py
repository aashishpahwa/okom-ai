"""The in-house verifier's decisions, with DNS and SMTP replaced by tables.

No database and no network: the value is in what the verifier concludes from what the
network says, so the network is a fake and every conclusion is pinned.
"""

from __future__ import annotations

from typing import Any

from core.providers.verify import (
    DomainProfile,
    EmailVerifier,
    Probe,
    candidate_addresses,
    classify_rcpt,
    parse_doh_answer,
    pattern_of,
    people_from_titles,
    provider_from_mx,
    split_name,
)


def verifier(
    mx: dict[str, list[str]] | None = None,
    answers: dict[str, Probe] | None = None,
    *,
    default: Probe | None = None,
    smtp: bool = True,
) -> tuple[EmailVerifier, list[str]]:
    """A verifier whose resolver and prober read from tables; returns it and the RCPT log."""
    asked: list[str] = []
    table = mx or {}
    replies = answers or {}
    fallback = default or Probe(False, 550, "5.1.1 user unknown")

    async def resolve(domain: str, record: str) -> list[str]:
        if record == "MX":
            return table.get(domain, [])
        return []

    async def probe(_mx: str, _from: str, rcpt: str) -> Probe:
        asked.append(rcpt)
        return replies.get(rcpt, fallback)

    return EmailVerifier(resolver=resolve, prober=probe, smtp=smtp), asked


async def test_syntax_and_throwaway_domains_never_touch_the_network() -> None:
    v, asked = verifier()
    assert (await v.verify("not-an-address")).reason == "malformed_address"
    assert (await v.verify("a..b@x.com")).reason == "malformed_address"
    verdict = await v.verify("x@mailinator.com")
    assert verdict.status == "invalid" and verdict.disposable
    assert asked == []


async def test_a_domain_without_mail_servers_is_invalid() -> None:
    v, asked = verifier(mx={})
    verdict = await v.verify("sam@nowhere.test")
    assert (verdict.status, verdict.reason, verdict.method) == ("invalid", "no_mail_server", "dns")
    assert asked == []


async def test_a_confirmed_mailbox_on_a_strict_domain_is_valid() -> None:
    v, asked = verifier(
        mx={"acme.test": ["mx.acme.test"]},
        answers={"sam@acme.test": Probe(True, 250, "ok")},
    )
    verdict = await v.verify("sam@acme.test")
    assert verdict.status == "valid"
    assert verdict.reason == "mailbox_confirmed"
    assert verdict.catch_all is False
    assert verdict.mx == "mx.acme.test"
    # The real address, then a random one to tell strict from accept-all.
    assert asked[0] == "sam@acme.test"
    assert asked[1].startswith("okom-probe-") and asked[1].endswith("@acme.test")


async def test_an_accept_all_domain_is_probable_never_valid() -> None:
    """The server says yes to a random mailbox, so its yes to this one is not evidence.
    About a third of business domains behave this way; calling them valid ships bounces."""
    v, _ = verifier(mx={"acme.test": ["mx.acme.test"]}, default=Probe(True, 250, "ok"))
    verdict = await v.verify("anyone@acme.test")
    assert verdict.status == "probable"
    assert verdict.reason == "accept_all_domain"
    assert verdict.catch_all is True
    assert verdict.as_lead_fields()["email_status"] == "probable"


async def test_a_rejected_mailbox_is_invalid() -> None:
    v, _ = verifier(mx={"acme.test": ["mx.acme.test"]})
    verdict = await v.verify("gone@acme.test")
    assert (verdict.status, verdict.reason, verdict.smtp_code) == (
        "invalid",
        "mailbox_rejected",
        550,
    )


async def test_a_silent_mail_server_leaves_the_address_unverified_with_its_servers() -> None:
    v, _ = verifier(mx={"acme.test": ["mx.acme.test"]}, default=Probe(None, 0, "connect_failed"))
    verdict = await v.verify("sam@acme.test")
    assert verdict.status == "unverified"
    assert verdict.reason == "mail_server_did_not_answer"
    assert verdict.mx == "mx.acme.test"
    info = await v.verify("info@acme.test")
    assert info.role is True


async def test_smtp_can_be_switched_off() -> None:
    v, asked = verifier(mx={"acme.test": ["mx.acme.test"]}, smtp=False)
    verdict = await v.verify("sam@acme.test")
    assert verdict.status == "unverified"
    assert verdict.reason == "mail_server_found_not_probed"
    assert asked == []


async def test_find_pattern_stops_at_the_first_pattern_the_server_accepts() -> None:
    v, asked = verifier(
        mx={"acme.test": ["mx.acme.test"]},
        answers={"psharma@acme.test": Probe(True, 250, "ok")},
    )
    verdict = await v.find_pattern("Priya", "Sharma", "acme.test")
    assert verdict is not None
    assert verdict.email == "psharma@acme.test"
    assert verdict.reason == "pattern_confirmed"
    # Random mailbox first (accept-all check), then patterns in prior order until the hit.
    assert asked[0].startswith("okom-probe-")
    assert asked[1:] == ["priya.sharma@acme.test", "psharma@acme.test"]


async def test_find_pattern_cannot_confirm_on_an_accept_all_domain() -> None:
    """A guess with nothing behind it is not a result. The domain has taught us no
    pattern, the server confirms nothing, so there is no address."""
    v, asked = verifier(mx={"acme.test": ["mx.acme.test"]}, default=Probe(True, 250, "ok"))
    verdict = await v.find_pattern("Priya", "Sharma", "acme.test")
    assert verdict is None
    assert len(asked) == 1, "no point probing patterns a server accepts blindly"


async def test_find_pattern_on_an_accept_all_domain_uses_what_deliveries_taught() -> None:
    """Two delivered addresses on `flast` outrank the global prior, and the answer is
    probable, not valid: the server still cannot confirm it."""
    v, asked = verifier(mx={"acme.test": ["mx.acme.test"]}, default=Probe(True, 250, "ok"))
    profile = await v.profile("acme.test")
    profile.patterns = {"flast": 2, "first.last": 1}
    verdict = await v.find_pattern("Priya", "Sharma", "acme.test")
    assert verdict is not None
    assert (verdict.email, verdict.status, verdict.reason) == (
        "psharma@acme.test",
        "probable",
        "learned_pattern",
    )
    assert verdict.pattern == "flast" and verdict.catch_all is True
    assert len(asked) == 1


async def test_find_pattern_tries_learned_patterns_first_on_a_strict_domain() -> None:
    v, asked = verifier(
        mx={"acme.test": ["mx.acme.test"]},
        answers={"sharma.priya@acme.test": Probe(True, 250, "ok")},
    )
    (await v.profile("acme.test")).patterns = {"last.first": 3}
    verdict = await v.find_pattern("Priya", "Sharma", "acme.test")
    assert verdict is not None and verdict.email == "sharma.priya@acme.test"
    assert verdict.pattern == "last.first" and verdict.status == "valid"
    assert asked[1] == "sharma.priya@acme.test", "the domain's own pattern goes first"


async def test_find_pattern_gives_up_when_nothing_matches_or_the_server_is_silent() -> None:
    v, _ = verifier(mx={"acme.test": ["mx.acme.test"]})
    assert await v.find_pattern("Priya", "Sharma", "acme.test") is None
    quiet, _ = verifier(mx={"acme.test": ["mx.acme.test"]}, default=Probe(None, 0, ""))
    assert await quiet.find_pattern("Priya", "Sharma", "acme.test") is None
    nomx, _ = verifier()
    assert await nomx.find_pattern("Priya", "Sharma", "acme.test") is None


async def test_domain_profile_is_looked_up_once() -> None:
    calls: list[str] = []

    async def resolve(domain: str, record: str) -> list[str]:
        calls.append(f"{record}:{domain}")
        return ["mx.acme.test"] if record == "MX" else []

    async def probe(*_: Any) -> Probe:
        return Probe(True, 250, "ok")

    v = EmailVerifier(resolver=resolve, prober=probe)
    await v.verify("a@acme.test")
    await v.verify("b@acme.test")
    assert calls == ["MX:acme.test"]


def test_rcpt_codes_read_as_the_server_meant_them() -> None:
    assert classify_rcpt(250, "ok") is True
    assert classify_rcpt(550, "5.1.1 user unknown") is False
    assert classify_rcpt(450, "greylisted, try later") is None
    assert classify_rcpt(554, "5.7.1 relay access denied") is None
    assert classify_rcpt(552, "5.2.2 mailbox full") is False


def test_doh_answers_parse_by_priority_and_drop_null_mx() -> None:
    payload = {
        "Answer": [
            {"type": 15, "data": "20 alt.mail.test."},
            {"type": 15, "data": "10 mail.test."},
            {"type": 1, "data": "1.2.3.4"},
        ]
    }
    assert parse_doh_answer(payload, "MX") == ["mail.test", "alt.mail.test"]
    assert parse_doh_answer(payload, "A") == ["1.2.3.4"]
    assert parse_doh_answer({"Answer": [{"type": 15, "data": "0 ."}]}, "MX") == []
    assert parse_doh_answer({}, "MX") == []


def test_candidate_addresses_follow_the_common_patterns_in_order() -> None:
    """Sendburg's 336,782-profile distribution: first.last, then flast, then first."""
    assert candidate_addresses("Priya", "Sharma", "acme.test")[:4] == [
        "priya.sharma@acme.test",
        "psharma@acme.test",
        "priya@acme.test",
        "priyasharma@acme.test",
    ]
    assert candidate_addresses("Priya", "Sharma", "acme.test", preferred=["last", "first"])[:3] == [
        "sharma@acme.test",
        "priya@acme.test",
        "priya.sharma@acme.test",
    ]
    assert candidate_addresses("José", "O'Brien", "acme.test")[0] == "jose.obrien@acme.test"
    assert candidate_addresses("Priya", "", "acme.test") == ["priya@acme.test"]
    assert candidate_addresses("", "Sharma", "acme.test") == []
    assert len(set(candidate_addresses("Ana", "Ana", "acme.test"))) == len(
        candidate_addresses("Ana", "Ana", "acme.test")
    )


def test_names_split_without_honorifics_or_suffixes() -> None:
    assert split_name("Dr. Priya Sharma") == ("priya", "sharma")
    assert split_name("Priya S. Sharma, PhD") == ("priya", "sharma")
    assert split_name("Madonna") == ("madonna", "")
    assert split_name("") == ("", "")


def test_people_come_from_profile_titles_at_the_right_company() -> None:
    people = people_from_titles(
        [
            ("Priya Sharma - Head of L&D - Acme Labs | LinkedIn", "https://l/in/priya"),
            ("Rahul Verma – Founder at Acme Labs | LinkedIn", "https://l/in/rahul"),
            ("Someone Else - Head of L&D - Other Co | LinkedIn", "https://l/in/x"),
            ("Acme Labs | LinkedIn", "https://l/company/acme"),
            ("Priya Sharma - Acme Labs", "https://l/in/priya-dup"),
        ],
        "Acme Labs",
    )
    assert [(p.name, p.role) for p in people] == [
        ("Priya Sharma", "Head of L&D"),
        ("Rahul Verma", "Founder"),
    ]
    assert people[0].source == "https://l/in/priya"


async def test_a_closed_port_25_stops_costing_a_timeout_per_address() -> None:
    """Three mail servers that cannot be reached at all mean the port is closed here;
    every address after that is answered from DNS alone, without a probe."""
    v, asked = verifier(
        mx={f"d{i}.test": [f"mx.d{i}.test"] for i in range(6)},
        default=Probe(None, 0, "connect_failed"),
    )
    for i in range(6):
        verdict = await v.verify(f"sam@d{i}.test")
        assert verdict.status == "unverified"
        assert verdict.mx == f"mx.d{i}.test"
    assert v.port_closed is True
    assert len(asked) == 3
    assert (await v.verify("sam@d0.test")).reason == "mail_server_did_not_answer"


async def test_a_reachable_server_resets_the_unreachable_streak() -> None:
    v, asked = verifier(
        mx={"a.test": ["mx.a.test"], "b.test": ["mx.b.test"], "c.test": ["mx.c.test"]},
        answers={"sam@b.test": Probe(True, 250, "ok"), "sam@c.test": Probe(None, 0, "")},
        default=Probe(None, 0, "connect_failed"),
    )
    await v.verify("sam@a.test")
    await v.verify("sam@b.test")
    await v.verify("sam@a.test")
    assert v.port_closed is False


# ── Memory: what Okom's own sends have recorded ──────────────────────────────


def remembering(
    outcomes: dict[str, str], **kwargs: Any
) -> tuple[EmailVerifier, list[str], list[str]]:
    """A verifier with an outcome record; returns it, the RCPT log and the lookups made."""
    looked_up: list[str] = []

    async def lookup(email: str) -> dict[str, Any] | None:
        looked_up.append(email)
        outcome = outcomes.get(email)
        return (
            {"outcome": outcome, "smtp_code": 550 if outcome == "bounced" else 0}
            if outcome
            else None
        )

    base, asked = verifier(**kwargs)
    v = EmailVerifier(resolver=base._resolve, prober=base._probe, outcomes=lookup)
    return v, asked, looked_up


async def test_a_bounce_on_record_is_a_no_without_a_probe() -> None:
    v, asked, _ = remembering(
        {"gone@acme.test": "bounced"},
        mx={"acme.test": ["mx.acme.test"]},
        default=Probe(True, 250, "ok"),
    )
    verdict = await v.verify("gone@acme.test")
    assert (verdict.status, verdict.reason, verdict.method) == (
        "invalid",
        "bounced_before",
        "history",
    )
    assert asked == []


async def test_a_delivery_on_record_is_a_yes_even_on_an_accept_all_domain() -> None:
    v, asked, _ = remembering(
        {"sam@acme.test": "delivered", "ana@acme.test": "replied"},
        mx={"acme.test": ["mx.acme.test"]},
        default=Probe(True, 250, "ok"),
    )
    assert (await v.verify("sam@acme.test")).reason == "delivered_before"
    assert (await v.verify("ana@acme.test")).status == "valid"
    assert (await v.verify("new@acme.test")).status == "probable"
    assert len(asked) == 2, "only the unknown address reached the server"


async def test_find_pattern_skips_bounced_candidates_and_returns_delivered_ones() -> None:
    v, asked, _ = remembering(
        {"priya.sharma@acme.test": "bounced", "priya@acme.test": "delivered"},
        mx={"acme.test": ["mx.acme.test"]},
        default=Probe(True, 250, "ok"),
    )
    verdict = await v.find_pattern("Priya", "Sharma", "acme.test")
    assert verdict is not None
    assert (verdict.email, verdict.status, verdict.pattern) == ("priya@acme.test", "valid", "first")
    assert asked == [], "the record answered before any RCPT was needed"


async def test_a_greylisting_server_says_so() -> None:
    v, _ = verifier(
        mx={"acme.test": ["mx.acme.test"]}, default=Probe(None, 451, "4.7.1 try again later")
    )
    verdict = await v.verify("sam@acme.test")
    assert (verdict.status, verdict.reason) == ("unverified", "greylisted")


# ── The store: profiles outlive one verifier ─────────────────────────────────


class MemoryStore:
    def __init__(self, preloaded: dict[str, DomainProfile] | None = None) -> None:
        self.rows = dict(preloaded or {})
        self.saved: list[DomainProfile] = []

    async def load(self, domain: str) -> DomainProfile | None:
        return self.rows.get(domain)

    async def save(self, profile: DomainProfile) -> None:
        self.saved.append(profile)
        self.rows[profile.domain] = profile


async def test_a_stored_profile_skips_dns_and_the_accept_all_probe() -> None:
    store = MemoryStore(
        {"acme.test": DomainProfile("acme.test", mx=["mx.acme.test"], catch_all=True)}
    )
    calls: list[str] = []

    async def resolve(domain: str, record: str) -> list[str]:
        calls.append(record)
        return ["mx.acme.test"]

    asked: list[str] = []

    async def probe(_mx: str, _from: str, rcpt: str) -> Probe:
        asked.append(rcpt)
        return Probe(True, 250, "ok")

    v = EmailVerifier(resolver=resolve, prober=probe, store=store)
    verdict = await v.verify("sam@acme.test")
    assert verdict.status == "probable" and verdict.catch_all is True
    assert calls == [] and asked == [], "a known accept-all domain costs nothing to answer"


async def test_a_fresh_profile_is_saved_with_provider_and_accept_all_verdict() -> None:
    store = MemoryStore()

    async def resolve(domain: str, record: str) -> list[str]:
        return ["alt1.aspmx.l.google.com", "aspmx.l.google.com"] if record == "MX" else []

    async def probe(_mx: str, _from: str, rcpt: str) -> Probe:
        return Probe(rcpt == "sam@acme.test", 250 if rcpt == "sam@acme.test" else 550, "")

    v = EmailVerifier(resolver=resolve, prober=probe, store=store)
    verdict = await v.verify("sam@acme.test")
    assert verdict.status == "valid"
    saved = store.rows["acme.test"]
    assert saved.provider == "google"
    assert saved.catch_all is False and saved.negative_code == 550
    assert len(store.saved) == 2, "once after DNS, once after the accept-all probe"


async def test_a_stale_profile_keeps_its_learned_patterns() -> None:
    """The store hands back a profile with no MX when its network facts expired; the
    patterns it learned from deliveries survive the refresh."""
    store = MemoryStore({"acme.test": DomainProfile("acme.test", patterns={"flast": 4})})

    async def resolve(domain: str, record: str) -> list[str]:
        return ["mx.acme.test"] if record == "MX" else []

    async def probe(*_: Any) -> Probe:
        return Probe(True, 250, "ok")

    v = EmailVerifier(resolver=resolve, prober=probe, store=store)
    profile = await v.profile("acme.test")
    assert profile.mx == ["mx.acme.test"] and profile.patterns == {"flast": 4}


async def test_a_failing_store_does_not_break_verification() -> None:
    class Broken:
        async def load(self, domain: str) -> DomainProfile | None:
            raise RuntimeError("db down")

        async def save(self, profile: DomainProfile) -> None:
            raise RuntimeError("db down")

    async def resolve(domain: str, record: str) -> list[str]:
        return ["mx.acme.test"] if record == "MX" else []

    async def probe(_mx: str, _from: str, rcpt: str) -> Probe:
        return Probe(False, 550, "user unknown")

    v = EmailVerifier(resolver=resolve, prober=probe, store=Broken())
    assert (await v.verify("gone@acme.test")).status == "invalid"


# ── Pure functions ───────────────────────────────────────────────────────────


def test_provider_is_read_from_the_mx_host() -> None:
    assert provider_from_mx(["aspmx.l.google.com"]) == "google"
    assert provider_from_mx(["acme-com.mail.protection.outlook.com"]) == "microsoft"
    assert provider_from_mx(["mxa-00123.gslb.pphosted.com"]) == "proofpoint"
    assert provider_from_mx(["eu-smtp-inbound-1.mimecast.com"]) == "mimecast"
    assert provider_from_mx(["d123.a.ess.barracudanetworks.com"]) == "barracuda"
    assert provider_from_mx(["mx1.hc123.iphmx.com"]) == "ironport"
    assert provider_from_mx(["mx.zoho.eu"]) == "zoho"
    assert provider_from_mx(["mail.acme.test"]) == "other"
    assert provider_from_mx([]) == "none"


def test_pattern_of_reads_an_address_back_to_its_pattern() -> None:
    assert pattern_of("priya.sharma@acme.test", "Priya", "Sharma") == "first.last"
    assert pattern_of("psharma@acme.test", "priya", "sharma") == "flast"
    assert pattern_of("priya@acme.test", "priya", "sharma") == "first"
    assert pattern_of("sharma.priya@acme.test", "priya", "sharma") == "last.first"
    assert pattern_of("hello@acme.test", "priya", "sharma") == ""
    # "Lee Lee": the concatenations collide, but `last` is read before `first`.
    assert pattern_of("lee@acme.test", "Lee", "Lee") == "last"
