"""Execution audits arrive as a new, append-only table; nothing existing changes."""

import shutil
import sqlite3
from pathlib import Path

import pytest

from rka.infra.database import Database


@pytest.mark.asyncio
async def test_upgrade_from_062_adds_an_append_only_table(tmp_path, monkeypatch):
    source = Path(__file__).parents[2] / "rka/db/migrations"
    before = tmp_path / "before"
    before.mkdir()
    for migration in source.glob("*.sql"):
        if not migration.name.startswith("._") and int(migration.name.split("_", 1)[0]) <= 62:
            shutil.copy2(migration, before / migration.name)
    monkeypatch.setattr(Database, "_migrations_directory", staticmethod(lambda: before))
    db = Database(str(tmp_path / "legacy.db"))
    await db.connect()
    try:
        await db.initialize_schema()
        await db.initialize_phase2_schema()
        await db.execute(
            "INSERT INTO missions (id, project_id, phase, objective, status) "
            "VALUES ('mis_old', 'proj_default', 'test', 'Exact legacy objective', 'active')"
        )
        await db.commit()
        old = dict(await db.fetchone("SELECT * FROM missions WHERE id='mis_old'"))

        shutil.copy2(source / "063_execution_audits.sql", before / "063_execution_audits.sql")
        await db.initialize_schema()
        await db.initialize_schema()  # a second start applies nothing

        assert dict(await db.fetchone("SELECT * FROM missions WHERE id='mis_old'")) == old
        ledger = await db.fetchall("SELECT filename FROM schema_migrations")
        assert sum(row["filename"] == "063_execution_audits.sql" for row in ledger) == 1

        await db.execute(
            "INSERT INTO execution_audits (id, project_id, target_type, target_id, "
            "auditor_actor, verdict, summary) VALUES "
            "('eau_1', 'proj_default', 'mission', 'mis_old', 'brain', 'verified', 'checked')"
        )
        await db.commit()
        for statement in (
            "UPDATE execution_audits SET verdict = 'failed' WHERE id = 'eau_1'",
            "DELETE FROM execution_audits WHERE id = 'eau_1'",
        ):
            with pytest.raises(sqlite3.IntegrityError, match="append-only"):
                await db.execute(statement)
        for bad in (
            "('eau_2', 'proj_default', 'claim', 'x', 'brain', 'verified', 'checked')",
            "('eau_2', 'proj_default', 'mission', 'x', 'brain', 'approved', 'checked')",
            "('eau_2', 'proj_default', 'mission', 'x', 'import', 'verified', 'checked')",
            "('eau_2', 'proj_default', 'mission', 'x', 'brain', 'verified', '  ')",
        ):
            with pytest.raises(sqlite3.IntegrityError):
                await db.execute(
                    "INSERT INTO execution_audits (id, project_id, target_type, target_id, "
                    f"auditor_actor, verdict, summary) VALUES {bad}"
                )
    finally:
        await db.close()
