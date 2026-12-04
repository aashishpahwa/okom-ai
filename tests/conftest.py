"""Test fixtures.

These are integration tests against a real PostgreSQL database, not mocks. The two things
most worth testing in this foundation — that concurrent workers never claim the same job,
and that concurrent debits cannot overdraw a workspace — are properties of PostgreSQL's
locking. A mock would assert only that the code calls the functions I wrote, which is
precisely the part that is not in doubt.

Run with: make test   (which provisions outreach_test and applies migrations)
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator

import pytest

TEST_DB = os.environ.get("TEST_DATABASE_URL", "")

# core.config caches settings, so the environment must be set before it is first imported.
if TEST_DB:
    os.environ["DATABASE_URL"] = TEST_DB
    os.environ.setdefault("ENV", "test")

# A fixed key so credential round-trips are testable. Test-only: real deployments generate
# their own, and losing it makes stored mailbox credentials unreadable.
os.environ.setdefault("ENCRYPTION_KEY", "eHhY0Ux1lQfHtGHYqQ2n8dJ8W3fF5m1yq0kJv7cRZ0A=")

# A small, fixed grant the suite can assert against. Deliberately not the product default
# (`Settings.signup_credit_grant`, currently 100,000): the tests care that a grant lands and
# how much, not what the shipped figure happens to be, and coupling them means every
# repricing edits assertions that were never about pricing. Settings also reads a `.env` in
# the working directory, and a developer's copy may set a different grant, so pin it here:
# an environment variable outranks the dotenv file.
os.environ.setdefault("SIGNUP_CREDIT_GRANT", "1000")

requires_db = pytest.mark.skipif(
    not TEST_DB, reason="Set TEST_DATABASE_URL to run integration tests (see `make test`)."
)


@pytest.fixture(scope="session")
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
async def pool() -> AsyncIterator[object]:
    from core import db

    db._pool = None  # noqa: SLF001 - each test gets a pool bound to the test database
    pool = await db.get_pool()
    yield pool
    await db.close_pool()


@pytest.fixture
async def clean_db(pool: object) -> AsyncIterator[None]:
    """Truncate application tables between tests.

    Ordered by dependency and done with CASCADE so a schema change does not silently leave
    rows behind and make an unrelated test flaky.
    """
    from core import db

    async with db.acquire() as conn:
        await conn.execute(
            """
            TRUNCATE
                messages, enrollments, sequence_steps, sequences, suppressions, mailboxes,
                agent_messages, agent_threads, approvals, node_runs, campaign_runs,
                lead_events, leads, lead_schemas, campaign_blueprints, campaigns,
                usage_events, result_events, credit_ledger, jobs, workspace_brands,
                workspace_members,
                agent_actions, oauth_tokens, oauth_authorization_codes, oauth_grants,
                oauth_clients, personal_access_tokens, domain_profiles, address_outcomes,
                directory_evidence, directory_people, directory_organisations,
                directory_targets, directory_ticks, directory_state,
                workspaces, beta_access_requests, app_users
            RESTART IDENTITY CASCADE
            """
        )
        await conn.execute("DELETE FROM app_users")
    yield


@pytest.fixture
async def user_id(clean_db: None) -> str:
    from core import db

    # Goes through the same upsert the API uses on login, so the fixture exercises the
    # real path rather than a shortcut that could drift from it.
    handle = uuid.uuid4().hex[:12]
    return str(
        await db.fetchval(
            "SELECT sync_auth_user($1, $2, $3)",
            f"auth_{handle}",
            f"{handle}@example.test",
            "Test User",
        )
    )


@pytest.fixture
async def workspace(user_id: str) -> dict[str, str]:
    """A workspace with an owner and a starting credit balance."""
    from core.repositories import workspaces

    ws = await workspaces.create(name="Test Workspace", owner_user_id=user_id, credit_grant=1000)
    return {"id": ws["id"], "user_id": user_id}
