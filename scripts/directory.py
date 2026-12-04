#!/usr/bin/env python3
"""Operate the decision-maker directory from a shell.

    python scripts/directory.py stats
    python scripts/directory.py target add "fintech" --location "United Kingdom" --roles CEO,CFO,CTO
    python scripts/directory.py target list
    python scripts/directory.py target disable <id>
    python scripts/directory.py import domains.txt --industry fintech   # one domain per line
    python scripts/directory.py build acme.com [--model]                # one company, now
    python scripts/directory.py tick [--model]                          # one builder tick
    python scripts/directory.py export out.csv --industry fintech --function ceo,founder
    python scripts/directory.py forget priya@acme.com                   # a data-subject request
    python scripts/directory.py forget --domain acme.com

The worker runs the builder on its own every DIRECTORY_TICK_SECONDS; `tick` is the same
work once, for a box without a worker or to watch it go. Reads DATABASE_URL from the
environment or .env like the API. `--model` allows a model to read a page the plain reader
could not, which costs tokens; by default nothing here spends money.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import sys
from pathlib import Path

from core import db
from core.repositories import directory as directory_repo


def _read_lines(path: str) -> list[str]:
    return Path(path).read_text(encoding="utf-8").splitlines()


def _write_csv(path: str, rows: list[dict[str, object]]) -> None:
    with Path(path).open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0].keys()) if rows else ["domain"])
        writer.writeheader()
        writer.writerows(rows)


async def cmd_stats(_: argparse.Namespace) -> int:
    s = await directory_repo.stats()
    print(f"organisations: {s['organisations']:,} ({s['organisations_queued']:,} queued)")
    print(
        f"people: {s['people']:,} current, {s['people_with_usable_address']:,} with a usable "
        f"address, {s['opted_out']:,} opted out, {s['not_current']:,} left or unconfirmed"
    )
    if s["by_function"]:
        print("by function:")
        for row in s["by_function"]:
            print(
                f"  {row['function']:<18} {row['people']:>6}  with address {row['with_address']:>6}"
            )
    if s["by_industry"]:
        print("by industry:")
        for row in s["by_industry"]:
            print(f"  {row['industry']:<30} {row['organisations']:>6}")
    rows = await db.fetch(
        "SELECT industry, location, enabled, discovered, max_companies, last_run_at"
        " FROM directory_targets ORDER BY created_at"
    )
    if rows:
        print("targets:")
        for r in rows:
            state = "on " if r["enabled"] else "off"
            print(
                f"  [{state}] {r['industry']} {r['location'] or ''}  "
                f"{r['discovered']}/{r['max_companies']} companies, "
                f"last run {r['last_run_at'] or 'never'}"
            )
    ticks = await directory_repo.recent_ticks(limit=8)
    if ticks:
        print("last ticks (newest first):")
        for t in ticks:
            errors = t.get("errors") or []
            flag = " CRASHED" if t.get("crashed") else (f" {len(errors)} errors" if errors else "")
            print(
                f"  {t['ran_at']:%Y-%m-%d %H:%M}  built {t['built']} discovered {t['discovered']} "
                f"rechecked {t['rechecked']} refreshed {t['refreshed']} queued {t['queued']}{flag}"
            )
            for item in errors[:3]:
                print(f"      {item.get('where')}: {item.get('error')} {item.get('domain') or ''}")
    alert = await directory_repo.get_state("alert")
    if alert.get("open"):
        print(f"ALERT OPEN since {alert.get('sent_at')}: operators were mailed")
    return 0


async def cmd_target(args: argparse.Namespace) -> int:
    if args.action == "add":
        roles = [r.strip() for r in (args.roles or "").split(",") if r.strip()]
        row = await db.fetchrow(
            """
            INSERT INTO directory_targets (industry, location, roles, max_companies)
            VALUES ($1, $2, $3::text[], $4)
            ON CONFLICT (industry, location) DO UPDATE
                SET roles = EXCLUDED.roles, enabled = true, max_companies = EXCLUDED.max_companies
            RETURNING id
            """,
            args.industry.strip().lower(),
            (args.location or "").strip(),
            roles,
            args.max_companies,
        )
        print(
            f"target {row['id']}: {args.industry} {args.location or ''} roles={roles or 'default'}"
        )
        return 0
    if args.action == "list":
        for r in await db.fetch("SELECT * FROM directory_targets ORDER BY created_at"):
            state = "on " if r["enabled"] else "off"
            roles = list(r["roles"] or []) or "default"
            print(
                f"{r['id']}  {state}  {r['industry']}  {r['location'] or ''}"
                f"  roles={roles}  {r['discovered']}/{r['max_companies']}"
            )
        return 0
    result = await db.execute(
        "UPDATE directory_targets SET enabled = $2 WHERE id = $1",
        args.industry,
        args.action == "enable",
    )
    print(result)
    return 0


async def cmd_import(args: argparse.Namespace) -> int:
    from core.nodes.handlers import organisation_domain

    tags = tuple(t.strip() for t in (args.industry or "").split(",") if t.strip())
    count = 0
    for line in _read_lines(args.file):
        raw = line.strip()
        if not raw or raw.startswith("#"):
            continue
        name = ""
        if "," in raw:
            raw, name = (part.strip() for part in raw.split(",", 1))
        domain = organisation_domain(raw)
        if not domain:
            print(f"skipped {raw!r}: not a domain")
            continue
        await directory_repo.upsert_organisation(domain, name=name, industries=tags)
        count += 1
    print(f"queued {count} companies; the worker's directory.build tick will take them")
    return 0


async def cmd_build(args: argparse.Namespace) -> int:
    from core.osint import finder
    from worker.handlers.directory import platform_tools

    tools = platform_tools(use_model=args.model)
    built = await finder.build_organisation(
        tools, domain=args.domain, use_model=args.model, use_vendor=False
    )
    print(f"{built.domain}: sources {built.sources_used or 'none'}")
    for p in built.people:
        addr = f"  {p.email} ({p.email_status})" if p.email else ""
        print(f"  {p.name:<28} {p.title:<40} [{p.source}]{addr}")
    if not built.people:
        print("  nobody could be named with evidence")
    return 0


async def cmd_tick(args: argparse.Namespace) -> int:
    from worker.handlers.directory import platform_tools, run_once

    report = await run_once(platform_tools(use_model=args.model))
    print(", ".join(f"{k} {v}" for k, v in report.counts().items()))
    for item in report.errors:
        print(f"  {item.get('where')}: {item.get('error')} {item.get('domain') or ''}")
    return 1 if report.crashed else 0


async def cmd_export(args: argparse.Namespace) -> int:
    industries = tuple(t.strip() for t in (args.industry or "").split(",") if t.strip())
    functions = tuple(t.strip() for t in (args.function or "").split(",") if t.strip())
    rows = await directory_repo.export_rows(
        industries=industries, functions=functions, usable_only=not args.all
    )
    _write_csv(args.file, rows)
    print(f"wrote {len(rows)} people to {args.file}")
    return 0


async def cmd_forget(args: argparse.Namespace) -> int:
    n = await directory_repo.forget(email=args.email or "", domain=args.domain or "")
    print(f"deleted {n} people")
    return 0


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("stats").set_defaults(fn=cmd_stats)

    t = sub.add_parser("target")
    t.add_argument("action", choices=["add", "list", "enable", "disable"])
    t.add_argument("industry", nargs="?", default="")
    t.add_argument("--location", default="")
    t.add_argument("--roles", default="")
    t.add_argument("--max-companies", type=int, default=500)
    t.set_defaults(fn=cmd_target)

    i = sub.add_parser("import")
    i.add_argument("file")
    i.add_argument("--industry", default="")
    i.set_defaults(fn=cmd_import)

    b = sub.add_parser("build")
    b.add_argument("domain")
    b.add_argument("--model", action="store_true")
    b.set_defaults(fn=cmd_build)

    k = sub.add_parser("tick")
    k.add_argument("--model", action="store_true")
    k.set_defaults(fn=cmd_tick)

    e = sub.add_parser("export")
    e.add_argument("file")
    e.add_argument("--industry", default="")
    e.add_argument("--function", default="")
    e.add_argument("--all", action="store_true", help="include people without a usable address")
    e.set_defaults(fn=cmd_export)

    f = sub.add_parser("forget")
    f.add_argument("email", nargs="?", default="")
    f.add_argument("--domain", default="")
    f.set_defaults(fn=cmd_forget)
    return p


async def main(argv: list[str]) -> int:
    args = parser().parse_args(argv[1:])
    if args.command == "target" and args.action == "add" and not args.industry:
        print("target add needs an industry")
        return 2
    try:
        return int(await args.fn(args))
    finally:
        await db.close_pool()


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv)))
