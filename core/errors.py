"""Domain errors shared by the API and the worker.

The API maps these to HTTP status codes in one place (api/main.py) so handlers can raise
domain errors rather than HTTPException, and the worker can decide retry behaviour from
the error type rather than from string matching.
"""

from __future__ import annotations


class OutreachError(Exception):
    """Base class. `retryable` tells the worker whether a retry could plausibly help."""

    status_code = 500
    retryable = False

    def __init__(self, message: str, **context: object) -> None:
        super().__init__(message)
        self.message = message
        self.context = context


class NotFound(OutreachError):
    status_code = 404


class Forbidden(OutreachError):
    """The caller is authenticated but not a member of the workspace they addressed."""

    status_code = 403


class Unauthorized(OutreachError):
    status_code = 401


class ValidationError(OutreachError):
    status_code = 422


class Conflict(OutreachError):
    status_code = 409


class InsufficientCredits(OutreachError):
    """Raised before a metered provider call when the workspace cannot afford it.

    Never retryable: retrying spends nothing and fails identically until the workspace
    tops up, and a retry loop here would hammer the queue for the life of the campaign.
    """

    status_code = 402
    retryable = False

    def __init__(self, workspace_id: str, required: int, balance: int) -> None:
        super().__init__(
            f"Workspace {workspace_id} needs {required} credits but has {balance}.",
            workspace_id=workspace_id,
            required=required,
            balance=balance,
        )
        self.required = required
        self.balance = balance


class UnprofitableCampaign(OutreachError):
    """Raised when a campaign's vendor cost has run far ahead of what it has delivered.

    Since vendor operations stopped debiting the customer (they are billed for results
    instead), the workspace balance no longer brakes a campaign that searches and researches
    forever without finding a single contact. This is that brake, and it is deliberately a
    distinct failure: the workspace can pay, the user's own budget is fine, and the campaign
    is simply not producing anything for what it is consuming.

    Never retryable -- retrying resumes the same unproductive graph against the same
    ceiling.
    """

    status_code = 402
    retryable = False

    def __init__(self, campaign_id: str, cost: int, earned: int, ceiling: int) -> None:
        super().__init__(
            f"Campaign {campaign_id} has cost {cost} credits to run and delivered "
            f"{earned} credits of results, past its ceiling of {ceiling}.",
            campaign_id=campaign_id,
            cost=cost,
            earned=earned,
            ceiling=ceiling,
        )


class BudgetExceeded(OutreachError):
    """Raised when a campaign has spent at or beyond its own per-campaign cap.

    Distinct from InsufficientCredits: the workspace balance may be fine, but the user's
    own budget_credits limit for this campaign says to stop. Never retryable -- retrying
    starts the same node against the same exhausted cap.
    """

    status_code = 402
    retryable = False

    def __init__(self, campaign_id: str, cap: int, spent: int) -> None:
        super().__init__(
            f"Campaign {campaign_id} has spent {spent} credits against a budget of {cap}.",
            campaign_id=campaign_id,
            cap=cap,
            spent=spent,
        )
        self.campaign_id = campaign_id
        self.cap = cap
        self.spent = spent


class ProviderError(OutreachError):
    """An upstream API failed. Retryable unless it was a 4xx we caused."""

    status_code = 502
    retryable = True

    def __init__(
        self, provider: str, message: str, *, retryable: bool = True, **context: object
    ) -> None:
        super().__init__(f"{provider}: {message}", provider=provider, **context)
        self.provider = provider
        self.retryable = retryable


class RecipientRefused(ProviderError):
    """The receiving side said no to the address, not to us.

    Raised by the SMTP sender when the server rejects `RCPT TO`. It is a fact about the
    recipient, so the worker records it against the lead and the address, and leaves the
    mailbox alone: a dead address is not a broken credential, and one bad lead must not
    take the customer's inbox offline.
    """

    def __init__(self, recipients: dict[str, tuple[int, str]]) -> None:
        self.recipients = recipients
        first = next(iter(recipients.values()), (0, ""))
        self.code = int(first[0] or 0)
        self.reply = str(first[1] or "")
        summary = "; ".join(f"{addr}: {code} {msg}" for addr, (code, msg) in recipients.items())
        super().__init__("smtp", f"recipient refused: {summary}", retryable=False)


class ProviderConfigurationError(ProviderError):
    """A permanent error in the selected provider's local configuration.

    These errors occur before an upstream request can repair anything: retrying a worker
    would only consume attempts until an operator corrects the configuration.
    """

    def __init__(self, provider: str, message: str, **context: object) -> None:
        super().__init__(provider, message, retryable=False, **context)
