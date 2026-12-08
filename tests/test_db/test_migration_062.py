"""Mission execution provenance is additive and leaves existing missions as they were."""

import shutil
from pathlib import Path

import pytest

from rka.infra.database import Database

NEW_COLUMNS = {
    "executor_target",
    "executor_model",
    "workspace_ref",
    "base_commit_sha",
    "session_ref",
    "linked_experiment_id",
}


@pytest.mark.asyncio
async def test_upgrade_from_061_adds_nullable_columns_and_is_repeatable(tmp_path, monkeypatch):
    source = Path(__file__).parents[2] / "rka/db/migrations"
    before = tmp_path / "before"
    before.mkdir()
    for migration in source.glob("*.sql"):
        if not migration.name.startswith("._") and int(migration.name.split("_", 1)[0]) <= 61:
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
        assert not NEW_COLUMNS & set(old)

        shutil.copy2(
            source / "062_mission_execution_provenance.sql",
            before / "062_mission_execution_provenance.sql",
        )
        await db.initialize_schema()
        await db.initialize_schema()  # a second start applies nothing

        new = dict(await db.fetchone("SELECT * FROM missions WHERE id='mis_old'"))
        assert NEW_COLUMNS <= set(new)
        assert all(new[column] is None for column in NEW_COLUMNS)
        assert {key: new[key] for key in old} == old
        ledger = await db.fetchall("SELECT filename FROM schema_migrations")
        assert sum(row["filename"] == "062_mission_execution_provenance.sql" for row in ledger) == 1
        indexes = await db.fetchall("PRAGMA index_list('missions')")
        assert any(row["name"] == "idx_missions_linked_experiment" for row in indexes)
    finally:
        await db.close()
