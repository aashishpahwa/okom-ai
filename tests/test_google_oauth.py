"""Google OAuth for a mailbox, with the HTTP call stubbed.

Runs on a bare checkout: no database, no Google project, no network. What is worth pinning
here is not the happy path, which Google tests for us by rejecting anything malformed, but
the three ways this flow fails silently in production if the details drift.
"""

from __future__ import annotations

from datetime import UTC, datetime
from urllib.parse import parse_qs, urlparse

import pytest

from core.errors import ProviderError
from core.mail import google_oauth

# ─── The authorisation URL ───────────────────────────────────────────────────


def _query(url: str) -> dict[str, list[str]]:
    return parse_qs(urlparse(url).query)


def test_consent_url_always_forces_a_fresh_refresh_token() -> None:
    """Without prompt=consent a reconnecting user gets no refresh token.

    Google issues one only at first consent. The mailbox would then send for an hour and
    die, which looks like an unrelated fault a week later.
    """
    params = _query(
        google_oauth.authorization_url(
            client_id="client-1",
            redirect_uri="https://okom.ai/api/oauth/google/callback",
            state="s",
        )
    )
    assert params["access_type"] == ["offline"]
    assert params["prompt"] == ["consent"]


def test_consent_url_asks_for_the_scope_that_allows_smtp_and_imap() -> None:
    """Narrower Gmail scopes are REST-only, and would silently break sending."""
    params = _query(
        google_oauth.authorization_url(client_id="c", redirect_uri="https://x/cb", state="s")
    )
    assert params["scope"] == ["https://mail.google.com/"]
    assert params["state"] == ["s"]
    assert params["redirect_uri"] == ["https://x/cb"]


def test_login_hint_is_sent_when_known() -> None:
    """So a user with several Google accounts lands on the one they typed."""
    plain = _query(
        google_oauth.authorization_url(client_id="c", redirect_uri="https://x", state="s")
    )
    hinted = _query(
        google_oauth.authorization_url(
            client_id="c", redirect_uri="https://x", state="s", login_hint="sam@acme.com"
        )
    )
    assert "login_hint" not in plain
    assert hinted["login_hint"] == ["sam@acme.com"]


# ─── The SASL handshake ──────────────────────────────────────────────────────


def test_xoauth2_matches_the_sasl_format() -> None:
    """One byte wrong here is an authentication failure with no useful message."""
    expected = "user=sam@acme.com\x01auth=Bearer tok\x01\x01"
    assert google_oauth.xoauth2("sam@acme.com", "tok") == expected


def test_xoauth2_b64_is_the_same_string_encoded() -> None:
    import base64

    encoded = google_oauth.xoauth2_b64("sam@acme.com", "tok")
    assert base64.b64decode(encoded).decode() == google_oauth.xoauth2("sam@acme.com", "tok")


# ─── Token exchange ──────────────────────────────────────────────────────────


async def test_exchange_refuses_a_grant_with_no_refresh_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Storing this would give a mailbox that works for an hour and then stops.

    It happens whenever the account has authorised this client before, so the message has
    to name the fix rather than report a missing field.
    """

    async def fake_post(payload: dict) -> dict:
        return {"access_token": "at", "expires_in": 3600}

    monkeypatch.setattr(google_oauth, "_post_token", fake_post)

    with pytest.raises(ProviderError) as raised:
        await google_oauth.exchange_code(
            client_id="c", client_secret="s", code="code", redirect_uri="https://x/cb"
        )
    assert "refresh token" in str(raised.value)
    assert "myaccount.google.com/permissions" in str(raised.value)


async def test_exchange_returns_tokens_that_expire_before_google_says(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The margin is what stops a token lapsing between the check and the send."""

    async def fake_post(payload: dict) -> dict:
        return {"access_token": "at", "refresh_token": "rt", "expires_in": 3600}

    monkeypatch.setattr(google_oauth, "_post_token", fake_post)

    tokens = await google_oauth.exchange_code(
        client_id="c", client_secret="s", code="code", redirect_uri="https://x/cb"
    )
    assert tokens.refresh_token == "rt"
    remaining = (tokens.expires_at - datetime.now(UTC)).total_seconds()
    assert 3600 - google_oauth.EXPIRY_MARGIN_SECONDS - 30 < remaining < 3600


async def test_refresh_does_not_require_a_new_refresh_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Google omits it on refresh, which must not be read as a failure."""

    async def fake_post(payload: dict) -> dict:
        return {"access_token": "at2", "expires_in": 3600}

    monkeypatch.setattr(google_oauth, "_post_token", fake_post)

    tokens = await google_oauth.refresh_access_token(
        client_id="c", client_secret="s", refresh_token="rt"
    )
    assert tokens.access_token == "at2"
    assert tokens.refresh_token == ""
