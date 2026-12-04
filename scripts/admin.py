#!/usr/bin/env python3
"""Grant and revoke the operator flag.

Deliberately a CLI and not a screen in the product. Every other beta operation moved into
the admin console, but the ability to create more operators did not: a web form that can
promote its own caller is one bug away from letting anyone hand themselves the list. The
first operator is created here, by someone with access to the box, and everything else
happens in the app.

    python scripts/admin.py list
    python scripts/admin.py grant someone@company.com
    python scripts/admin.py revoke someone@company.com

Reads DATABASE_URL from the environment or .env, exactly like the API. The address must
already have signed in once, because app_users is populated on login. `grant` also applies
today's ADMIN_DAILY_CREDITS to every workspace the operator owns.
"""

from __future__ import annotations

import asyncio
import sys

from core import db
from core.repositories import admins


async def _set_flag(email: str, value: bool) -> int:
    row = await db.fetchrow(
        """
        UPDATE app_users SET is_admin = $2, updated_at = now()
        WHERE lower(email) = lower($1)
        RETURNING email, is_admin
        """,
        email.strip(),
        value,
    )
    if row is None:
        print(f"No account for {email}. They must sign in once before being granted.")
        return 1
    print(f"{row['email']} is_admin={row['is_admin']}")
    if value:
        # Today's allowance lands now rather than at the next hourly tick, so the balance
        # moves while the operator is watching.
        for g in await admins.grant_daily_credits():
            print(
                f"Granted {g['credits']:,} credits to workspace {g['workspace_id']} "
                f"(balance {g['balance']:,})"
            )
    return 0


async def main(argv: list[str]) -> int:
    if len(argv) < 2 or argv[1] not in {"list", "grant", "revoke"}:
        print(__doc__)
        return 2
    if argv[1] in {"grant", "revoke"} and len(argv) < 3:
        print(__doc__)
        return 2

    await db.get_pool()
    try:
        if argv[1] == "list":
            rows = await db.fetch("SELECT email, name FROM app_users WHERE is_admin ORDER BY email")
            if not rows:
                print("(no operators)")
            for r in rows:
                print(f"{str(r['email']):40} {str(r['name'] or '')}")
            return 0
        return await _set_flag(argv[2], argv[1] == "grant")
    finally:
        await db.close_pool()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main(sys.argv)))
