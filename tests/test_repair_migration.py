"""One-time data repairs are tested against the actual migration text."""

from __future__ import annotations

from pathlib import Path

from tests.conftest import requires_db

pytestmark = [requires_db]


async def test_failed_node_repair_only_closes_affected_running_runs(
    clean_db: None, workspace: dict
) -> None:
    from core import db
    from core.repositories import campaigns as campaigns_repo

    graph = {
        "nodes": [
            {
                "id": "seed",
                "kind": "seed_input",
                "config": {"values": ["a.com"]},
                "inputs": [],
            },
            {
                "id": "seq",
                "kind": "enroll_sequence",
                "config": {"steps": [{"label": "A", "delay_days": 0, "prompt": "x"}]},
                "inputs": ["seed"],
            },
        ]
    }

    affected = await campaigns_repo.create(workspace["id"], "Affected", "g")
    affected_blueprint = await campaigns_repo.save_blueprint(affected["id"], graph)
    affected_run = await campaigns_repo.start_run(
        affected["id"], workspace["id"], affected_blueprint["id"]
    )
    await db.execute(
        "UPDATE node_runs SET status = 'failed', error = 'old failure'"
        " WHERE run_id = $1 AND node_id = 'seed'",
        affected_run["id"],
    )

    untouched = await campaigns_repo.create(workspace["id"], "Untouched", "g")
    untouched_blueprint = await campaigns_repo.save_blueprint(untouched["id"], graph)
    untouched_run = await campaigns_repo.start_run(
        untouched["id"], workspace["id"], untouched_blueprint["id"]
    )

    path = (
        Path(__file__).parent.parent
        / "db"
        / "migrations"
        / "20260902000100_repair_failed_campaign_runs.sql"
    )
    await db.execute(path.read_text(encoding="utf-8"))

    repaired = await db.fetchrow(
        "SELECT status, error, finished_at FROM campaign_runs WHERE id = $1",
        affected_run["id"],
    )
    assert repaired["status"] == "failed"
    assert repaired["error"] == "old failure"
    assert repaired["finished_at"] is not None
    assert await db.fetchval("SELECT status FROM campaigns WHERE id = $1", affected["id"]) == (
        "failed"
    )

    assert (
        await db.fetchval("SELECT status FROM campaign_runs WHERE id = $1", untouched_run["id"])
        == "running"
    )
    assert await db.fetchval("SELECT status FROM campaigns WHERE id = $1", untouched["id"]) == (
        "running"
    )
