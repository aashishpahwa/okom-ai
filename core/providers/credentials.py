"""Tenant-scoped, encrypted credentials. Never return secrets through an API.

Workspace credentials replace a complete provider bundle (not individual fields): mixing
one customer's Tomba key with the deployment's secret would bill the wrong account.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from core import db
from core.config import get_settings
from core.errors import ValidationError
from core.security import decrypt, encrypt

PROVIDERS = {
    "exa": ("exa_api_key",),
    "tomba": ("tomba_api_key", "tomba_secret"),
    "apollo": ("apollo_api_key",),
    "tavily": ("tavily_api_key",),
    "langsearch": ("langsearch_api_key",),
    "companies_house": ("companies_house_api_key",),
    "reoon": ("reoon_api_key",),
    "openai": ("openai_api_key",),
    "anthropic": ("anthropic_api_key",),
    "openai_compatible": ("openai_compatible_api_key",),
}


@dataclass(repr=False)
class Credentials:
    values: dict[str, tuple[str, ...]] = field(default_factory=dict, repr=False)
    sources: dict[str, str] = field(default_factory=dict)

    def has(self, provider: str) -> bool:
        return bool(self.values.get(provider)) and all(self.values[provider])

    def key(self, provider: str) -> str:
        return self.values.get(provider, ("",))[0]

    def status(self) -> list[dict[str, object]]:
        return [
            {"provider": p, "configured": self.has(p), "source": self.sources.get(p, "none")}
            for p in PROVIDERS
        ]


def deployment_credentials() -> Credentials:
    settings = get_settings()
    result = Credentials()
    for provider, fields in PROVIDERS.items():
        values = tuple(str(getattr(settings, f, "") or "").strip() for f in fields)
        if all(values):
            result.values[provider] = values
            result.sources[provider] = "deployment"
    return result


async def resolve(workspace_id: str) -> Credentials:
    result = deployment_credentials()
    rows = await db.fetch(
        """SELECT DISTINCT ON (provider) provider, credentials_encrypted
           FROM workspace_provider_keys WHERE workspace_id = $1
           ORDER BY provider, id DESC""",
        workspace_id,
    )
    for row in rows:
        provider = row["provider"]
        if provider in PROVIDERS:
            result.values[provider] = tuple(json.loads(decrypt(row["credentials_encrypted"])))
            result.sources[provider] = "workspace"
    return result


async def save(workspace_id: str, provider: str, api_key: str, secret: str = "") -> None:
    if provider not in PROVIDERS:
        raise ValidationError("Unsupported provider.")
    values = (api_key.strip(), secret.strip()) if provider == "tomba" else (api_key.strip(),)
    if not all(values):
        raise ValidationError("A complete credential is required; Tomba needs key and secret.")
    await db.execute(
        """INSERT INTO workspace_provider_keys (workspace_id, provider, credentials_encrypted)
           VALUES ($1, $2, $3)""",
        workspace_id,
        provider,
        encrypt(json.dumps(values)),
    )
