#!/usr/bin/env python3
"""Apply SQL migrations in filename order, tracking what has run.

Deliberately minimal. The same files apply to a local PostgreSQL for tests and to the
hosted Neon database for deploys; the only difference is the connection string.

Usage: python scripts/migrate.py [DATABASE_URL]
"""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MIGRATIONS = ROOT / "db" / "migrations"


def psql(db_url: str, *args: str, sql: str | None = None) -> str:
    cmd = ["psql", db_url, "-v", "ON_ERROR_STOP=1", "--no-psqlrc", "-t", "-A", *args]
    result = subprocess.run(cmd, input=sql, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        sys.stderr.write(result.stderr)
        raise SystemExit(f"psql failed (exit {result.returncode})")
    return result.stdout.strip()


def main() -> None:
    db_url = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("DATABASE_URL", "")
    if not db_url:
        raise SystemExit("Pass a DATABASE_URL as argv[1] or set it in the environment.")

    psql(
        db_url,
        sql="""
        CREATE TABLE IF NOT EXISTS schema_migrations (
          filename    text PRIMARY KEY,
          checksum    text NOT NULL,
          applied_at  timestamptz NOT NULL DEFAULT now()
        );
        -- Migration bookkeeping is not application data. Deny it to end-user roles
        -- outright: the local shim's default privileges would otherwise hand
        -- authenticated users DELETE on this table.
        ALTER TABLE schema_migrations ENABLE ROW LEVEL SECURITY;
        REVOKE ALL ON schema_migrations FROM PUBLIC;
        """,
    )

    applied: dict[str, str] = {}
    rows = psql(db_url, sql="SELECT filename || '|' || checksum FROM schema_migrations;")
    for line in filter(None, rows.splitlines()):
        name, _, checksum = line.partition("|")
        applied[name] = checksum

    files = sorted(MIGRATIONS.glob("*.sql"))
    if not files:
        print("No migrations found.")
        return

    ran = 0
    for path in files:
        # Explicit UTF-8: read_text() defaults to the locale encoding, which is cp1252 on a
        # default Windows install. These files carry non-ASCII characters in their comment
        # headers, so a locale read decodes them differently and yields a different hash --
        # making the guard report every already-applied migration as tampered with.
        body = path.read_text(encoding="utf-8")
        checksum = hashlib.sha256(body.encode()).hexdigest()[:16]

        if path.name in applied:
            if applied[path.name] != checksum:
                # Editing an applied migration means dev and production silently diverge.
                # Loud failure here is far cheaper than discovering it in production.
                raise SystemExit(
                    f"{path.name} changed after it was applied "
                    f"({applied[path.name]} -> {checksum}). Write a new migration instead."
                )
            continue

        print(f"  applying {path.name}")
        # One transaction per file. Without -1 psql commits statement by statement, so a
        # file that fails halfway (a DROP CONSTRAINT that succeeded, an ADD that did not)
        # leaves the schema in a state no migration describes and every re-run fails at
        # the same DROP. Nothing in db/migrations uses CONCURRENTLY, which -1 forbids.
        psql(db_url, "-1", "-f", str(path))
        psql(
            db_url,
            sql=(
                "INSERT INTO schema_migrations (filename, checksum) "
                f"VALUES ('{path.name}', '{checksum}');"
            ),
        )
        ran += 1

    print(f"Migrations up to date ({ran} applied, {len(files) - ran} already current).")


if __name__ == "__main__":
    main()
