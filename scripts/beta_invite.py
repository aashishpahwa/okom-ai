#!/usr/bin/env python3
"""Operate the closed beta from a terminal.

There is no admin UI for this on purpose: the list is short, the people reading it are the
founders, and a CLI over the same repository the API uses is one screen of code.

    python scripts/beta_invite.py list [pending|invited|redeemed|declined]
    python scripts/beta_invite.py invite someone@company.com
    python scripts/beta_invite.py decline someone@company.com

Reads DATABASE_URL from the environment or .env, exactly like the API.
"""

from __future__ import annotations

import asyncio
import sys

from core import db
from core.repositories import beta


def _print_rows(rows: list[dict[str, object]]) -> None:
    if not rows:
        print("(none)")
        return
    for r in rows:
        code = r.get("invite_code") or ""
        print(
            f"{str(r['status']):9} {str(r['email']):40} {str(r.get('company') or ''):24} "
            f"{str(r.get('monthly_volume') or ''):14} {code}"
        )


async def main(argv: list[str]) -> int:
    if len(argv) < 2 or argv[1] not in {"list", "invite", "decline"}:
        print(__doc__)
        return 2

    await db.get_pool()
    try:
        command = argv[1]
        if command == "list":
            _print_rows(await beta.list_requests(argv[2] if len(argv) > 2 else None))
        elif command == "invite":
            row = await beta.invite(argv[2])
            print(f"Invited {row['email']}\nCode: {row['invite_code']}")
        elif command == "decline":
            row = await beta.decline(argv[2])
            print(f"Declined {row['email']}")
    finally:
        await db.close_pool()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main(sys.argv)))
