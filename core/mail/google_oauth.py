"""Google OAuth for a mailbox, using the customer's own client credentials.

Okom does not hold a verified Google app. Reading a Gmail inbox needs the restricted
`https://mail.google.com/` scope, and Google obliges the app owner to pass an annual CASA
security assessment before any non-test user may grant it. Rather than block on that, the
customer registers an OAuth client in their own Google Cloud project and pastes its id and
secret in. They are then both the developer and the user of that client: a
Workspace-internal app needs no verification, has no hundred-user cap, and crucially no
seven-day refresh-token expiry, which is what makes a nine-day follow-up delay survive.

The scope is `https://mail.google.com/` because it is the only one that authorises SMTP
and IMAP over XOAUTH2. That keeps the send loop and the reply reader exactly as they are:
only the login handshake changes, not the scheduler, the threading or the UID bookkeeping.

None of this is throwaway when Okom does get verified. The same flow runs against a
platform-wide client id and secret; the form simply stops asking for them.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode

import httpx

from core.errors import ProviderError

AUTH_ENDPOINT = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_ENDPOINT = "https://oauth2.googleapis.com/token"
PROFILE_ENDPOINT = "https://gmail.googleapis.com/gmail/v1/users/me/profile"

# The only scope that authorises SMTP and IMAP. Narrower Gmail scopes are REST-only.
SCOPE = "https://mail.google.com/"

# Gmail's own hosts, so a mailbox connected this way is never asked to type them.
SMTP_HOST = "smtp.gmail.com"
SMTP_PORT = 587
IMAP_HOST = "imap.gmail.com"
IMAP_PORT = 993

TIMEOUT = httpx.Timeout(30.0, connect=10.0)

# Refresh a little before Google's stated expiry, so a token cannot lapse mid-send.
EXPIRY_MARGIN_SECONDS = 120


@dataclass(slots=True)
class TokenSet:
    access_token: str
    expires_at: datetime
    # Absent on a refresh: Google issues one only at first consent, which is why the
    # authorisation URL below always sends prompt=consent.
    refresh_token: str = ""


def xoauth2(username: str, access_token: str) -> str:
    """The SASL XOAUTH2 initial response, unencoded.

    smtplib and imaplib each base64 it themselves, so handing them the raw string keeps one
    definition of the format instead of two subtly different ones.
    """
    return f"user={username}\x01auth=Bearer {access_token}\x01\x01"


def xoauth2_b64(username: str, access_token: str) -> str:
    return base64.b64encode(xoauth2(username, access_token).encode()).decode()


def authorization_url(
    *, client_id: str, redirect_uri: str, state: str, login_hint: str = ""
) -> str:
    """Where to send the browser to ask the mailbox owner for consent.

    `access_type=offline` with `prompt=consent` is not belt and braces. Google issues a
    refresh token only on a first consent, so a user reconnecting a mailbox they once
    authorised would otherwise come back with an access token, no refresh token, and a
    mailbox that dies silently an hour later.
    """
    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": SCOPE,
        "access_type": "offline",
        "prompt": "consent",
        "include_granted_scopes": "true",
        "state": state,
    }
    if login_hint:
        params["login_hint"] = login_hint
    return f"{AUTH_ENDPOINT}?{urlencode(params)}"


def _expires_at(payload: dict) -> datetime:
    seconds = int(payload.get("expires_in") or 3600)
    return datetime.now(UTC) + timedelta(seconds=max(60, seconds - EXPIRY_MARGIN_SECONDS))


def _describe(response: httpx.Response) -> str:
    """Google's token errors are actionable, but only if the reason survives to the UI."""
    try:
        body = response.json()
    except ValueError:
        return response.text[:200]
    reason = str(body.get("error") or response.status_code)
    detail = str(body.get("error_description") or "").strip()
    if reason == "invalid_grant":
        return (
            "Google rejected the stored authorisation (invalid_grant). The consent was "
            "revoked, the OAuth client was deleted, or the app is still in Testing mode, "
            "where authorisations expire after seven days. Reconnect the mailbox."
        )
    if reason == "invalid_client":
        return (
            "Google did not recognise that client id and secret. Check they were copied "
            "from the same OAuth client, and that it is a Web application client."
        )
    return f"{reason}: {detail}" if detail else reason


async def _post_token(payload: dict) -> dict:
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            response = await client.post(TOKEN_ENDPOINT, data=payload)
    except httpx.TimeoutException as exc:
        raise ProviderError("google_oauth", "Google timed out", retryable=True) from exc
    except httpx.HTTPError as exc:
        raise ProviderError(
            "google_oauth", f"could not reach Google: {exc}", retryable=True
        ) from exc

    if response.status_code >= 400:
        # A bad grant or client will not fix itself; the mailbox needs reconnecting.
        raise ProviderError("google_oauth", _describe(response), retryable=False)
    return dict(response.json())


async def exchange_code(
    *, client_id: str, client_secret: str, code: str, redirect_uri: str
) -> TokenSet:
    """Trade the one-time code from the callback for tokens."""
    payload = await _post_token(
        {
            "client_id": client_id,
            "client_secret": client_secret,
            "code": code,
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
        }
    )
    refresh_token = str(payload.get("refresh_token") or "")
    if not refresh_token:
        raise ProviderError(
            "google_oauth",
            "Google returned no refresh token, so this mailbox could only send for one "
            "hour. This happens when the account has authorised this OAuth client before. "
            "Remove Okom at myaccount.google.com/permissions and connect again.",
            retryable=False,
        )
    return TokenSet(
        access_token=str(payload.get("access_token") or ""),
        refresh_token=refresh_token,
        expires_at=_expires_at(payload),
    )


async def refresh_access_token(
    *, client_id: str, client_secret: str, refresh_token: str
) -> TokenSet:
    payload = await _post_token(
        {
            "client_id": client_id,
            "client_secret": client_secret,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        }
    )
    return TokenSet(
        access_token=str(payload.get("access_token") or ""),
        expires_at=_expires_at(payload),
    )


async def profile_email(access_token: str) -> str:
    """The address that actually consented.

    Asked for so the connect flow can refuse a mismatch rather than store a mailbox that
    sends as somebody else. Uses the Gmail profile rather than the userinfo endpoint so no
    second scope is needed.
    """
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            response = await client.get(
                PROFILE_ENDPOINT, headers={"Authorization": f"Bearer {access_token}"}
            )
    except httpx.HTTPError as exc:
        raise ProviderError(
            "google_oauth", f"could not reach Gmail: {exc}", retryable=True
        ) from exc

    if response.status_code >= 400:
        raise ProviderError("google_oauth", _describe(response), retryable=False)
    return str(response.json().get("emailAddress") or "").strip().lower()
