"""Mailbox connection, suppression list, and the public unsubscribe endpoint."""

from __future__ import annotations

import json
from typing import Any, Literal
from urllib.parse import urlencode

from cryptography.fernet import InvalidToken
from fastapi import APIRouter, Depends
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel, EmailStr, Field, field_validator

from api.deps import WorkspaceContext, get_workspace_context
from core.config import get_settings
from core.errors import NotFound, OutreachError, ValidationError
from core.mail import google_oauth, smtp
from core.repositories import sequences as sequences_repo
from core.security import decrypt_within, encrypt

router = APIRouter(tags=["mailboxes"])


class ConnectMailboxRequest(BaseModel):
    email: EmailStr
    display_name: str = Field(default="", max_length=120)
    smtp_host: str = Field(min_length=1, max_length=255)
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_username: str = ""
    smtp_password: str = Field(min_length=1)
    imap_host: str = ""
    imap_port: int = 993
    daily_cap: int = Field(default=40, ge=1, le=500)
    start_warmup: bool = True
    warmup_daily_increment: int = Field(
        default=sequences_repo.DEFAULT_WARMUP_INCREMENT, ge=1, le=500
    )

    @field_validator("smtp_password")
    @classmethod
    def _strip_app_password(cls, value: str) -> str:
        """Google presents app passwords as "abcd efgh ijkl mnop" and people paste them
        that way. The spaces are display only, so keeping them turns a correct password
        into a rejected login the user has no way to explain."""
        stripped = "".join(value.split())
        if not stripped:
            raise ValueError("App password cannot be blank")
        return stripped


class GoogleOAuthStartRequest(BaseModel):
    email: EmailStr
    display_name: str = Field(default="", max_length=120)
    # The customer's own OAuth client, registered in their own Google Cloud project.
    client_id: str = Field(min_length=1, max_length=255)
    client_secret: str = Field(min_length=1, max_length=255)
    # Supplied by the browser because the API has no reliable view of its own public URL:
    # uvicorn runs without --proxy-headers behind Traefik, so request.url_for() would hand
    # back the container address. The value is the one the customer registered with Google,
    # and Google refuses any redirect it does not already know, so it cannot point anywhere.
    redirect_uri: str = Field(min_length=1, max_length=500)
    return_url: str = Field(default="", max_length=500)
    daily_cap: int = Field(default=40, ge=1, le=500)
    start_warmup: bool = True
    warmup_daily_increment: int = Field(
        default=sequences_repo.DEFAULT_WARMUP_INCREMENT, ge=1, le=500
    )


class UpdateMailboxRequest(BaseModel):
    """Sending controls on an already-connected mailbox. Every field is optional.

    Credentials are absent on purpose: they are verified by logging in before they are
    stored, so changing them means reconnecting the mailbox rather than editing it.
    """

    display_name: str | None = Field(default=None, max_length=120)
    daily_cap: int | None = Field(default=None, ge=1, le=500)
    warmup_daily_increment: int | None = Field(default=None, ge=1, le=500)
    # True starts a ramp when none is running, and leaves a running one where it is.
    warmup: bool | None = None
    # 'error' is not offered: that is a state the sender reports, not one a user chooses.
    status: Literal["active", "paused"] | None = None


class SuppressRequest(BaseModel):
    email: str = ""
    domain: str = ""
    note: str = ""


@router.get("/workspaces/{workspace_id}/mailboxes")
async def list_mailboxes(
    ctx: WorkspaceContext = Depends(get_workspace_context),
) -> list[dict[str, Any]]:
    return await sequences_repo.list_mailboxes(ctx.workspace_id)


@router.post("/workspaces/{workspace_id}/mailboxes", status_code=201)
async def connect_mailbox(
    body: ConnectMailboxRequest,
    ctx: WorkspaceContext = Depends(get_workspace_context),
) -> dict[str, Any]:
    """Verify the credentials by logging in, then store them encrypted.

    Verifying up front matters: a mailbox that only fails at send time strands a campaign
    mid-sequence, which is far harder for the user to diagnose than a red field on a form.
    """
    credentials = {
        "host": body.smtp_host,
        "port": body.smtp_port,
        "username": body.smtp_username or str(body.email),
        "password": body.smtp_password,
        "use_tls": body.smtp_port != 465,
    }
    await smtp.verify_credentials(credentials)

    return await sequences_repo.create_mailbox(
        ctx.workspace_id,
        email=str(body.email),
        display_name=body.display_name,
        smtp_host=body.smtp_host,
        smtp_port=body.smtp_port,
        smtp_username=body.smtp_username or str(body.email),
        smtp_password=body.smtp_password,
        imap_host=body.imap_host,
        imap_port=body.imap_port,
        daily_cap=body.daily_cap,
        start_warmup=body.start_warmup,
        warmup_daily_increment=body.warmup_daily_increment,
    )


@router.patch("/workspaces/{workspace_id}/mailboxes/{mailbox_id}")
async def update_mailbox(
    mailbox_id: str,
    body: UpdateMailboxRequest,
    ctx: WorkspaceContext = Depends(get_workspace_context),
) -> dict[str, Any]:
    """Adjust the cap, the warm-up ramp, or whether the mailbox sends at all.

    Without this a mailbox was fixed at whatever it was connected with: an already-warm
    address had to serve a ramp it did not need, and pausing one meant disconnecting it and
    losing its warm-up history.
    """
    mailbox = await sequences_repo.get_mailbox(mailbox_id)
    if mailbox["workspace_id"] != ctx.workspace_id:
        raise NotFound("Mailbox not found in this workspace")

    return await sequences_repo.update_mailbox(
        mailbox_id,
        display_name=body.display_name,
        daily_cap=body.daily_cap,
        warmup_daily_increment=body.warmup_daily_increment,
        warmup=body.warmup,
        status=body.status,
    )


@router.delete("/workspaces/{workspace_id}/mailboxes/{mailbox_id}", status_code=204)
async def disconnect_mailbox(
    mailbox_id: str, ctx: WorkspaceContext = Depends(get_workspace_context)
) -> None:
    from core import db

    mailbox = await sequences_repo.get_mailbox(mailbox_id)
    if mailbox["workspace_id"] != ctx.workspace_id:
        raise NotFound("Mailbox not found in this workspace")
    await db.execute("DELETE FROM mailboxes WHERE id = $1", mailbox_id)


# ─── Google OAuth ──────────────────────────────────────────────

STATE_TTL_SECONDS = 600


def _sign_state(payload: dict[str, str]) -> str:
    """Fernet is the state parameter.

    The callback cannot be authenticated the usual way, because Google redirects a browser
    to it and no bearer token survives that hop. So the state has to be the authorisation:
    encrypted means a caller cannot read which workspace it names, signed means they cannot
    forge one, and the ten-minute TTL on the way back means a captured URL is not a
    standing key. A bare workspace id here would let anyone attach a mailbox to any tenant.
    """
    return encrypt(json.dumps(payload))


def _read_state(state: str) -> dict[str, str]:
    try:
        raw = decrypt_within(state, ttl_seconds=STATE_TTL_SECONDS)
    except InvalidToken as exc:
        raise ValidationError(
            "That Google authorisation link has expired or is not valid. "
            "Start connecting the mailbox again."
        ) from exc
    return dict(json.loads(raw))


def _return_to(return_url: str, **params: str) -> str:
    """Where to drop the browser afterwards, refusing anywhere we do not serve.

    The return URL rides in the signed state, so only the person who started the flow chose
    it, but an allow-list against the configured browser origins keeps this from becoming
    an open redirect if that state is ever loosened.
    """
    allowed = get_settings().cors_origin_list
    if not return_url or not any(return_url.startswith(origin) for origin in allowed):
        return ""
    separator = "&" if "?" in return_url else "?"
    return f"{return_url}{separator}{urlencode(params)}"


@router.post("/workspaces/{workspace_id}/mailboxes/google/start")
async def start_google_oauth(
    body: GoogleOAuthStartRequest,
    ctx: WorkspaceContext = Depends(get_workspace_context),
) -> dict[str, str]:
    """Write the mailbox row, then hand back the consent URL to send the browser to.

    The row exists before the redirect so the callback needs to carry only an opaque id.
    The client secret therefore never appears in a URL, and a consent the user abandons
    leaves a visible paused mailbox instead of silence.
    """
    mailbox = await sequences_repo.create_google_mailbox(
        ctx.workspace_id,
        email=str(body.email),
        display_name=body.display_name or str(body.email).split("@")[0],
        client_id=body.client_id,
        client_secret=body.client_secret,
        daily_cap=body.daily_cap,
        start_warmup=body.start_warmup,
        warmup_daily_increment=body.warmup_daily_increment,
    )
    state = _sign_state(
        {
            "mailbox_id": mailbox["id"],
            "workspace_id": ctx.workspace_id,
            "redirect_uri": body.redirect_uri,
            "return_url": body.return_url,
        }
    )
    return {
        "authorization_url": google_oauth.authorization_url(
            client_id=body.client_id,
            redirect_uri=body.redirect_uri,
            state=state,
            login_hint=str(body.email),
        ),
        "mailbox_id": mailbox["id"],
    }


# response_model=None because the return is a union of two Response types, which FastAPI
# would otherwise try to build a Pydantic response model from and fail at import.
@router.get("/oauth/google/callback", include_in_schema=False, response_model=None)
async def google_oauth_callback(
    state: str = "", code: str = "", error: str = ""
) -> RedirectResponse | HTMLResponse:
    """Where Google sends the browser back. Deliberately unauthenticated; see _sign_state."""
    try:
        payload = _read_state(state)
    except OutreachError as exc:
        return _oauth_result("", "Could not finish connecting", str(exc))

    return_url = payload.get("return_url", "")
    mailbox_id = payload.get("mailbox_id", "")

    if error or not code:
        reason = (
            "You cancelled the Google consent screen."
            if error == "access_denied"
            else (f"Google returned an error: {error or 'no authorisation code'}.")
        )
        await sequences_repo.set_mailbox_status(mailbox_id, "error", reason)
        return _oauth_result(return_url, "Mailbox not connected", reason)

    try:
        client = await sequences_repo.google_oauth_client(mailbox_id)
        tokens = await google_oauth.exchange_code(
            client_id=client["client_id"],
            client_secret=client["client_secret"],
            code=code,
            redirect_uri=payload.get("redirect_uri", ""),
        )
        granted = await google_oauth.profile_email(tokens.access_token)
        mailbox = await sequences_repo.get_mailbox(mailbox_id)
        if granted and granted != mailbox["email"]:
            # Storing this would send every campaign from an address the user never chose.
            raise ValidationError(
                f"That mailbox was set up for {mailbox['email']}, but you signed in as "
                f"{granted}. Sign in as {mailbox['email']}, or connect {granted} instead."
            )
        await sequences_repo.complete_google_oauth(
            mailbox_id,
            refresh_token=tokens.refresh_token,
            access_token=tokens.access_token,
            expires_at=tokens.expires_at,
        )
    except OutreachError as exc:
        await sequences_repo.set_mailbox_status(mailbox_id, "error", str(exc))
        return _oauth_result(return_url, "Mailbox not connected", str(exc))

    return _oauth_result(
        return_url,
        "Mailbox connected",
        "Google authorised this mailbox. You can close this tab.",
        connected=True,
    )


def _oauth_result(
    return_url: str, title: str, message: str, *, connected: bool = False
) -> RedirectResponse | HTMLResponse:
    target = _return_to(return_url, mailbox="connected" if connected else "error", detail=message)
    if target:
        return RedirectResponse(target, status_code=303)
    return HTMLResponse(
        UNSUB_PAGE.format(title=title, message=message), status_code=200 if connected else 400
    )


# ─── Suppression ─────────────────────────────────────────────────────────────


@router.get("/workspaces/{workspace_id}/suppressions")
async def list_suppressions(
    ctx: WorkspaceContext = Depends(get_workspace_context),
) -> list[dict[str, Any]]:
    return await sequences_repo.list_suppressions(ctx.workspace_id)


@router.post("/workspaces/{workspace_id}/suppressions", status_code=201)
async def add_suppression(
    body: SuppressRequest, ctx: WorkspaceContext = Depends(get_workspace_context)
) -> list[dict[str, Any]]:
    """Block an address or a whole domain by hand. Returns the refreshed list."""
    email = body.email.strip().lower()
    domain = body.domain.strip().lower().lstrip("@")
    if not email and not domain:
        raise ValidationError("Give an email address or a domain to block.")
    if email and ("@" not in email or " " in email):
        raise ValidationError(f"{body.email.strip()!r} is not an email address.")
    if domain and ("." not in domain or "@" in domain or " " in domain):
        raise ValidationError(f"{body.domain.strip()!r} is not a domain.")
    await sequences_repo.suppress(
        ctx.workspace_id, email=email, domain=domain, reason="manual", note=body.note.strip()
    )
    return await sequences_repo.list_suppressions(ctx.workspace_id)


@router.delete("/workspaces/{workspace_id}/suppressions/{suppression_id}", status_code=204)
async def remove_suppression(
    suppression_id: str, ctx: WorkspaceContext = Depends(get_workspace_context)
) -> None:
    """Lift a block. Deliberate, so a mistyped domain does not silence a whole prospect list."""
    await sequences_repo.delete_suppression(ctx.workspace_id, suppression_id)


# ─── Unsubscribe (public) ────────────────────────────────────────────────────

# The one page a recipient ever sees. Cream paper and ink, like the rest of Okom, rather
# than the dark default that read as a different product.
UNSUB_PAGE = """<!doctype html>
<html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Unsubscribed</title>
<style>
 body{{font-family:system-ui,-apple-system,"Segoe UI",sans-serif;background:#f5f2ea;color:#0f1f1a;
      display:flex;align-items:center;justify-content:center;min-height:100vh;margin:0;padding:1.5rem}}
 .card{{max-width:26rem;padding:2rem;border:1.5px solid #0f1f1a;border-radius:24px;
        background:#fbfaf6;text-align:center}}
 h1{{font-size:1.15rem;font-weight:600;letter-spacing:-0.01em;margin:0 0 .5rem}}
 p{{color:#4a5a54;font-size:.95rem;line-height:1.55;margin:0}}
 .mark{{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:.7rem;letter-spacing:.18em;
        text-transform:uppercase;color:#6b7a74;margin-top:1.5rem}}
</style></head>
<body><div class="card"><h1>{title}</h1><p>{message}</p>
<div class="mark">okom by koso</div></div></body></html>"""


@router.get("/u/{token}", response_class=HTMLResponse, include_in_schema=False)
async def unsubscribe(token: str) -> HTMLResponse:
    """One-click unsubscribe. Deliberately unauthenticated.

    A recipient has no account here, so requiring a login to opt out would be no opt-out at
    all. The token is per message and unguessable, and the only thing it can do is add an
    address to a suppression list, so the blast radius of a leaked token is that someone
    stops receiving email.
    """
    message = await sequences_repo.find_by_unsubscribe_token(token)
    if message is None:
        return HTMLResponse(
            UNSUB_PAGE.format(
                title="Link not recognised",
                message="This unsubscribe link is not valid. It may already have been used.",
            ),
            status_code=404,
        )

    await sequences_repo.suppress(
        message["workspace_id"],
        email=message["to_email"],
        reason="unsubscribed",
        note="One-click unsubscribe",
    )

    if message.get("enrollment_id"):
        await sequences_repo.finish(
            message["enrollment_id"], "unsubscribed", "Recipient unsubscribed"
        )

    return HTMLResponse(
        UNSUB_PAGE.format(
            title="You're unsubscribed",
            message=(f"{message['to_email']} will not receive any further email from this sender."),
        )
    )


@router.post("/u/{token}", response_class=HTMLResponse, include_in_schema=False)
async def unsubscribe_post(token: str) -> HTMLResponse:
    """RFC 8058 one-click, which mail clients POST to rather than GET."""
    return await unsubscribe(token)
