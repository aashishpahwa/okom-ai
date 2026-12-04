"""Job handlers.

Importing this package registers every handler with the worker's registry. `worker/__main__`
imports it for exactly that side effect; a handler module that is never imported is a job
kind that dead-letters as "no handler registered".
"""

from worker.handlers import (  # noqa: F401
    admin_credits,
    beta_mail,
    brand,
    campaign,
    deliveries,
    directory,
    inbox_sync,
    replies,
    sending,
)

__all__ = [
    "admin_credits",
    "beta_mail",
    "brand",
    "campaign",
    "deliveries",
    "directory",
    "inbox_sync",
    "replies",
    "sending",
]
