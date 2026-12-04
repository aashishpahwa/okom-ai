"""Request and response models."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field, field_validator


class CreateWorkspaceRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    # Asked once at signup. Optional, because a user who does not want to answer should not
    # be blocked from reaching the product.
    website_url: str = Field(default="", max_length=500)

    @field_validator("website_url")
    @classmethod
    def normalize_url(cls, value: str) -> str:
        value = value.strip()
        if value and "://" not in value:
            return f"https://{value}"
        return value


class WorkspaceResponse(BaseModel):
    id: str
    name: str
    slug: str
    plan: str
    credit_balance: int
    timezone: str
    send_window_start: int = 9
    send_window_end: int = 17
    send_on_weekends: bool = False
    # Reply labels the workspace sends agent drafts for without a human reading them.
    reply_auto_send_labels: list[str] = Field(default_factory=list)
    role: str | None = None
    created_at: datetime


class PlanResponse(BaseModel):
    key: str
    name: str
    monthly_price_usd: float
    annual_price_usd: float | None = None
    credit_allowance: int
    mailbox_limit: int
    topup_price_usd_per_1000: float | None = None
    features: dict[str, Any] = Field(default_factory=dict)
    description: str
    sort_order: int


class UpdateWorkspaceRequest(BaseModel):
    name: str | None = Field(default=None, max_length=120)
    timezone: str | None = None
    # Any hour of the clock, in either order. start < end is a working day, start > end is
    # an overnight window that crosses midnight, and start == end means around the clock.
    # See `core.mail.window` for the rule the scheduler reads.
    send_window_start: int | None = Field(default=None, ge=0, le=23)
    send_window_end: int | None = Field(default=None, ge=0, le=23)
    send_on_weekends: bool | None = None
    reply_auto_send_labels: list[str] | None = None

    @field_validator("reply_auto_send_labels")
    @classmethod
    def known_labels_only(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        from core.repositories.replies import AUTO_SEND_LABELS

        unknown = sorted(set(value) - set(AUTO_SEND_LABELS))
        if unknown:
            raise ValueError(
                f"Auto-send is only available for {', '.join(AUTO_SEND_LABELS)}; "
                f"got {', '.join(unknown)}."
            )
        return sorted(set(value), key=AUTO_SEND_LABELS.index)


class ResolveReplyDraftRequest(BaseModel):
    """Approve sends the draft, with any edits made in the inbox. Reject discards it."""

    approve: bool = True
    subject: str | None = Field(default=None, max_length=300)
    body_html: str | None = Field(default=None, max_length=20000)


class BrandResponse(BaseModel):
    id: str
    workspace_id: str
    is_default: bool
    website_url: str
    company_name: str
    summary: str
    what_we_sell: str
    icp: str
    tone_notes: str
    proof_points: list[str]
    source: str
    research_status: str
    research_error: str
    use_in_emails: bool
    researched_at: datetime | None = None


class UpdateBrandRequest(BaseModel):
    """Every field optional: the review screen saves partial edits as the user types."""

    website_url: str | None = Field(default=None, max_length=500)
    company_name: str | None = Field(default=None, max_length=200)
    summary: str | None = Field(default=None, max_length=4000)
    what_we_sell: str | None = Field(default=None, max_length=2000)
    icp: str | None = Field(default=None, max_length=2000)
    tone_notes: str | None = Field(default=None, max_length=2000)
    proof_points: list[str] | None = None
    use_in_emails: bool | None = None

    @field_validator("website_url")
    @classmethod
    def normalize_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if value and "://" not in value:
            return f"https://{value}"
        return value


class MemberResponse(BaseModel):
    user_id: str
    email: str | None = None
    name: str | None = None
    role: str
    created_at: datetime


class CreditSummary(BaseModel):
    balance: int
    recent: list[dict[str, Any]]
    # Credits charged for one delivered contact, the only thing a balance is spent on.
    result_price: int = 0


class UserResponse(BaseModel):
    id: str
    email: str
    name: str = ""
    # Drives whether the app offers the operator console at all. The API re-checks on
    # every admin route; this is for the navigation, not for the gate.
    is_admin: bool = False
    # Requests waiting on an operator. Always 0 for everyone else, so the number of people
    # who asked for access is not readable by the people asking.
    beta_pending: int = 0


# ─── Closed beta ─────────────────────────────────────────────────────────────


class RequestAccessRequest(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    name: str = Field(default="", max_length=120)
    company: str = Field(default="", max_length=120)
    website: str = Field(default="", max_length=500)
    use_case: str = Field(default="", max_length=2000)
    monthly_volume: str = Field(default="", max_length=40)

    @field_validator("email")
    @classmethod
    def looks_like_an_address(cls, value: str) -> str:
        value = value.strip().lower()
        local, _, domain = value.partition("@")
        if not local or "." not in domain:
            raise ValueError("Enter a work email address.")
        return value


class AccessRequestResponse(BaseModel):
    email: str
    status: str


class RedeemInviteRequest(BaseModel):
    code: str = Field(min_length=4, max_length=40)


class BetaRequestResponse(BaseModel):
    """One row of the beta list, as an operator sees it."""

    id: str
    email: str
    name: str = ""
    company: str = ""
    website: str = ""
    use_case: str = ""
    monthly_volume: str = ""
    status: str
    # Present once the row is invited. This is the only place the code is ever returned.
    invite_code: str | None = None
    invited_at: datetime | None = None
    redeemed_at: datetime | None = None
    created_at: datetime


class AdminEmailRequest(BaseModel):
    """The address to invite or decline.

    In the body rather than the path: an email in a URL segment has to be encoded, and a
    stray unencoded dot or plus turns a working address into a 404 nobody can explain.
    """

    email: str = Field(min_length=3, max_length=254)


class BetaStatusResponse(BaseModel):
    gated: bool
    has_access: bool


# ─── Operator usage analysis ─────────────────────────────────────────────────


class UsageOperationRow(BaseModel):
    """One vendor operation, across every workspace."""

    provider: str
    operation: str
    unit_kind: str
    events: int
    units: float
    credits: int
    usd: float
    share: float


class UsageNodeKindRow(BaseModel):
    kind: str
    events: int
    campaigns: int
    credits: int
    usd: float
    share: float


class CostPerResultRow(BaseModel):
    """What one delivered result cost, blended over the window.

    `credits_each` is null when nothing of that kind was produced: spend with no result is
    an undefined cost per result, never a free one.
    """

    result: str
    count: int
    credits_each: int | None = None
    usd_each: float | None = None


class UsageCampaignRow(BaseModel):
    campaign_id: str
    name: str
    workspace: str
    credits: int
    charged: int
    leads_qualified: int
    contacts_found: int
    emails_sent: int
    replies_received: int
    credits_per_qualified_lead: int | None = None
    credits_per_contact: int | None = None


class UsageDayRow(BaseModel):
    day: str
    credits: int
    events: int


class BilledResultRow(BaseModel):
    """One kind of result, as actually billed."""

    result: str
    results: int
    credits: int
    usd: float
    price_each: int


class UsageTotals(BaseModel):
    """`credits` is what the window cost us; `charged_credits` is what customers paid.

    Two numbers because vendor operations stopped debiting anyone: metering is cost of
    goods, result events are revenue, and the gap between them is the margin the result
    price is supposed to produce. `margin_multiple` is null on a window with no cost, where
    dividing would report infinite margin on an idle platform.
    """

    credits: int
    usd: float
    charged_credits: int
    charged_usd: float
    margin_credits: int
    margin_multiple: float | None = None
    results_billed: int
    events: int
    campaigns: int
    workspaces: int


class PlatformUsageResponse(BaseModel):
    """Everything needed to price a result, in one payload."""

    window_days: int
    credit_usd: float
    totals: UsageTotals
    billed_by_result: list[BilledResultRow]
    by_operation: list[UsageOperationRow]
    by_node_kind: list[UsageNodeKindRow]
    results: dict[str, int]
    cost_per_result: list[CostPerResultRow]
    daily: list[UsageDayRow]
    by_campaign: list[UsageCampaignRow]
