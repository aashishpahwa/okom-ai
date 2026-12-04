"""The builder starts itself, records itself, and says when it is failing.

What is proved: the default targets are seeded once and an operator's deletion stands;
every tick leaves a row with its errors; three failing ticks in a row mail the operators
once, not every five minutes, and a recovery mails once more.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from core import db
from core.config import get_settings
from core.errors import ProviderError
from core.mail.transactional import Mailer, TransactionalEmail
from core.osint import finder
from core.osint.targets import default_targets
from core.osint.wikidata import pick_entity
from core.providers.base import UsageContext
from core.repositories import directory
from tests.conftest import requires_db
from tests.test_directory import PageFetcher
from tests.test_execution import FakeVerifier
from worker.handlers import directory as tick


def test_an_industry_label_picks_the_field_not_the_film() -> None:
    rows = [
        {"id": "Q1", "label": "Logistics", "description": "2018 Swedish documentary film"},
        {
            "id": "Q2",
            "label": "logistics",
            "description": "management of the flow of resources, an industry",
        },
        {"id": "Q3", "label": "Logistics (journal)", "description": "academic journal"},
    ]
    assert pick_entity(rows, "logistics") == "Q2"
    assert (
        pick_entity(
            [{"id": "Q9", "label": "India", "description": "country in South Asia"}], "India"
        )
        == "Q9"
    )
    assert pick_entity([], "nothing") == ""


class CapturingMailer(Mailer):
    def __init__(self) -> None:
        super().__init__("key", "ops@okom.ai")
        self.sent: list[TransactionalEmail] = []

    async def send(self, email: TransactionalEmail) -> str | None:
        self.sent.append(email)
        return "id"


class BrokenFetcher:
    async def fetch(self, _ctx: Any, url: str, **_: Any) -> Any:
        raise ProviderError("http", f"could not resolve {url}", retryable=True)


class CrashingVerifier(FakeVerifier):
    async def find_pattern(self, *_: Any, **__: Any) -> Any:
        raise RuntimeError("port 25 is closed")

    async def profile(self, domain: str) -> Any:
        raise RuntimeError("DNS is down")


def _tools(fetcher: Any, verifier: Any) -> finder.Tools:
    return finder.Tools(
        usage=UsageContext(workspace_id="", campaign_id=None, node_id="test"),
        fetcher=fetcher,
        verifier=verifier,
    )


@pytest.fixture
def operators(monkeypatch: pytest.MonkeyPatch) -> CapturingMailer:
    mailer = CapturingMailer()
    monkeypatch.setattr(tick, "mailer_override", mailer)
    monkeypatch.setattr(get_settings(), "admin_emails", "ops@okom.ai, second@okom.ai")
    return mailer


@requires_db
async def test_default_targets_are_seeded_once_and_deletions_stand(clean_db: None) -> None:
    added = await tick.seed_default_targets()
    assert added == len(default_targets()) > 50
    assert await tick.seed_default_targets() == 0
    await db.execute("DELETE FROM directory_targets WHERE industry = 'logistics'")
    await tick.ensure_directory_scheduled()
    assert (
        await db.fetchval("SELECT count(*) FROM directory_targets WHERE industry = 'logistics'")
        == 0
    )
    assert await db.fetchval("SELECT count(*) FROM jobs WHERE kind = $1", tick.TICK) == 1
    roles = await db.fetchval(
        "SELECT roles FROM directory_targets WHERE industry = 'financial technology' LIMIT 1"
    )
    assert "CEO" in roles and "CTO" in roles


@requires_db
async def test_every_tick_leaves_a_row_with_its_errors(clean_db: None) -> None:
    await directory.upsert_organisation("acme.test", name="Acme")
    report = await tick.run_once(_tools(BrokenFetcher(), CrashingVerifier()))
    assert report.built == 0 and report.queued == 1
    rows = await directory.recent_ticks()
    assert len(rows) == 1
    assert rows[0]["queued"] == 1 and rows[0]["built"] == 0 and not rows[0]["crashed"]
    # The site could not be read, so nothing was built and the tick says why.
    assert rows[0]["errors"] and rows[0]["errors"][0]["where"] == "build.source"
    assert "site unreachable" in rows[0]["errors"][0]["error"]
    assert rows[0]["errors"][0]["domain"] == "acme.test"


@requires_db
async def test_three_failing_ticks_mail_the_operators_once_and_recovery_once(
    clean_db: None, operators: CapturingMailer
) -> None:
    for _ in range(3):
        await directory.upsert_organisation(f"co{_}.test", name="Co")
        report = await tick.run_once(_tools(BrokenFetcher(), CrashingVerifier()))
        assert report.failed
    assert [m.subject for m in operators.sent] == [
        "[Okom] The directory builder is failing",
        "[Okom] The directory builder is failing",
    ], "one mail per operator, once"
    body = operators.sent[0].body_html
    assert "site unreachable" in body and "scripts/directory.py stats" in body
    assert (await directory.get_state("alert"))["open"] is True

    # Another failing tick inside the cooldown is quiet.
    await directory.upsert_organisation("co9.test", name="Co")
    await tick.run_once(_tools(BrokenFetcher(), CrashingVerifier()))
    assert len(operators.sent) == 2

    # Past the cooldown, with the failure still on, it repeats.
    await directory.set_state(
        "alert", {"open": True, "sent_at": (datetime.now(UTC) - timedelta(hours=7)).isoformat()}
    )
    await directory.upsert_organisation("co8.test", name="Co")
    await tick.run_once(_tools(BrokenFetcher(), CrashingVerifier()))
    assert len(operators.sent) == 4

    # A tick that works again closes the incident with one more mail.
    await directory.upsert_organisation("acme.test", name="Acme")
    good = await tick.run_once(_tools(PageFetcher(), FakeVerifier()))
    assert good.built == 1 and not good.failed
    assert [m.subject for m in operators.sent[-2:]] == [
        "[Okom] The directory builder recovered",
        "[Okom] The directory builder recovered",
    ]
    assert (await directory.get_state("alert"))["open"] is False
    # And a quiet idle tick afterwards says nothing.
    await tick.run_once(_tools(PageFetcher(), FakeVerifier()))
    assert len(operators.sent) == 6


@requires_db
async def test_an_idle_tick_with_nothing_queued_is_not_a_failure(
    clean_db: None, operators: CapturingMailer
) -> None:
    for _ in range(4):
        report = await tick.run_once(_tools(BrokenFetcher(), CrashingVerifier()))
        assert not report.failed
    assert operators.sent == []


@requires_db
async def test_a_crashing_tick_is_recorded_and_still_counts(
    clean_db: None, operators: CapturingMailer, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def boom(*_: Any, **__: Any) -> int:
        raise RuntimeError("the database went away")

    monkeypatch.setattr(tick, "build_queued", boom)
    for _ in range(3):
        report = await tick.run_once(_tools(PageFetcher(), FakeVerifier()))
        assert report.crashed and report.failed
    rows = await directory.recent_ticks()
    assert all(r["crashed"] for r in rows) and rows[0]["errors"][0]["where"] == "tick"
    assert len(operators.sent) == 2
