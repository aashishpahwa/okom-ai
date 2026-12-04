#!/usr/bin/env python3
"""Apply migrations over Neon's SQL-over-HTTP endpoint.

Same files, same ordering and same checksum guard as scripts/migrate.py; the only
difference is the transport. Needed wherever the Postgres wire protocol on 5432 is not
reachable but HTTPS is: locked-down CI runners, serverless build steps, and this sandbox.

Usage: python scripts/migrate_http.py <postgres-connection-string>
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import urllib.parse
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
MIGRATIONS = ROOT / "db" / "migrations"


def sql_endpoint(conn_string: str) -> str:
    host = urllib.parse.urlparse(conn_string).hostname
    if not host:
        raise SystemExit("Could not read a host from the connection string.")
    return f"https://{host}/sql"


def split_statements(sql: str) -> list[str]:
    """Split a script into statements, respecting dollar-quoting and string literals.

    The HTTP endpoint speaks the extended query protocol, which accepts one statement per
    request. Splitting naively on ';' would cut every plpgsql function body in half, since
    those contain semicolons inside $$ ... $$.
    """
    statements: list[str] = []
    current: list[str] = []
    i = 0
    length = len(sql)
    in_single = False
    in_line_comment = False
    in_block_comment = False
    dollar_tag: str | None = None

    while i < length:
        char = sql[i]
        pair = sql[i : i + 2]

        if in_line_comment:
            current.append(char)
            if char == "\n":
                in_line_comment = False
            i += 1
            continue

        if in_block_comment:
            current.append(char)
            if pair == "*/":
                current.append(sql[i + 1])
                in_block_comment = False
                i += 2
                continue
            i += 1
            continue

        if dollar_tag:
            if sql.startswith(dollar_tag, i):
                current.append(dollar_tag)
                i += len(dollar_tag)
                dollar_tag = None
                continue
            current.append(char)
            i += 1
            continue

        if in_single:
            current.append(char)
            # '' inside a literal is an escaped quote, not the end of it.
            if char == "'":
                if sql[i + 1 : i + 2] == "'":
                    current.append("'")
                    i += 2
                    continue
                in_single = False
            i += 1
            continue

        if pair == "--":
            in_line_comment = True
            current.append(pair)
            i += 2
            continue

        if pair == "/*":
            in_block_comment = True
            current.append(pair)
            i += 2
            continue

        if char == "'":
            in_single = True
            current.append(char)
            i += 1
            continue

        if char == "$":
            end = sql.find("$", i + 1)
            # A dollar tag is $$ or $name$; anything else is just a dollar sign.
            if end != -1 and sql[i + 1 : end].replace("_", "").isalnum() or (end == i + 1):
                dollar_tag = sql[i : end + 1]
                current.append(dollar_tag)
                i = end + 1
                continue

        if char == ";":
            statements.append("".join(current).strip())
            current = []
            i += 1
            continue

        current.append(char)
        i += 1

    tail = "".join(current).strip()
    if tail:
        statements.append(tail)

    # Drop chunks that are only commentary. Checking `startswith("--")` would be wrong:
    # most statements here are preceded by an explanatory comment, and filtering on the
    # first two characters silently discards the SQL that follows it.
    return [s for s in statements if has_executable_sql(s)]


def has_executable_sql(statement: str) -> bool:
    """True when anything remains after removing comments and whitespace."""
    out: list[str] = []
    i = 0
    length = len(statement)
    while i < length:
        pair = statement[i : i + 2]
        if pair == "--":
            newline = statement.find("\n", i)
            if newline == -1:
                break
            i = newline + 1
            continue
        if pair == "/*":
            end = statement.find("*/", i + 2)
            if end == -1:
                break
            i = end + 2
            continue
        out.append(statement[i])
        i += 1
    return bool("".join(out).strip())


class HttpSql:
    def __init__(self, conn_string: str) -> None:
        self.endpoint = sql_endpoint(conn_string)
        self.headers = {
            "Neon-Connection-String": conn_string,
            "Content-Type": "application/json",
        }
        self.client = httpx.Client(timeout=120.0)

    def execute(self, statement: str, params: list[object] | None = None) -> dict:
        response = self.client.post(
            self.endpoint,
            headers=self.headers,
            content=json.dumps({"query": statement, "params": params or []}),
        )
        if response.status_code >= 400:
            raise RuntimeError(
                f"{response.status_code}: {response.text[:600]}\n--- statement ---\n"
                f"{statement[:400]}"
            )
        return response.json()


def main() -> None:
    conn = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("DATABASE_URL", "")
    if not conn:
        raise SystemExit("Pass a connection string as argv[1] or set DATABASE_URL.")

    db = HttpSql(conn)

    db.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
          filename    text PRIMARY KEY,
          checksum    text NOT NULL,
          applied_at  timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    db.execute("ALTER TABLE schema_migrations ENABLE ROW LEVEL SECURITY")
    db.execute("REVOKE ALL ON schema_migrations FROM PUBLIC")

    result = db.execute("SELECT filename, checksum FROM schema_migrations")
    applied = {row["filename"]: row["checksum"] for row in result.get("rows", [])}

    ran = 0
    for path in sorted(MIGRATIONS.glob("*.sql")):
        # Explicit UTF-8: read_text() defaults to the locale encoding, which is cp1252 on a
        # default Windows install. These files carry non-ASCII characters in their comment
        # headers, so a locale read decodes them differently and yields a different hash --
        # making the guard report every already-applied migration as tampered with.
        body = path.read_text(encoding="utf-8")
        checksum = hashlib.sha256(body.encode()).hexdigest()[:16]

        if path.name in applied:
            if applied[path.name] != checksum:
                raise SystemExit(
                    f"{path.name} changed after it was applied. Write a new migration instead."
                )
            continue

        statements = split_statements(body)
        print(f"  applying {path.name} ({len(statements)} statements)")
        for statement in statements:
            db.execute(statement)

        db.execute(
            "INSERT INTO schema_migrations (filename, checksum) VALUES ($1, $2)",
            [path.name, checksum],
        )
        ran += 1

    print(f"Migrations up to date ({ran} applied).")


if __name__ == "__main__":
    main()
