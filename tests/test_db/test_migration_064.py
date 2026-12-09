"""Migration 064: DOIs compare in normalised form; collisions are kept and reported (#269).

Records that already share a DOI in different spellings are not merged,
deleted or rewritten. The oldest of each group gets ``doi_normalized`` so the
new unique index can be built; the others keep NULL and are listed by
pending maintenance as ``literature_doi_collisions``.
"""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

import pytest
import pytest_asyncio

from rka.infra.database import Database
from rka.models.literature import LiteratureCreate, LiteratureUpdate
from rka.services.literature import LiteratureConflictError, LiteratureService
from rka.services.maintenance import MaintenanceService

MIGRATION = "064_normalize_literature_doi.sql"

# (id, project, doi, created_at)
LEGACY = [
    ("lit_a1", "proj_default", "10.1000/ABC", "2026-01-01T00:00:02Z"),
    ("lit_a2", "proj_default", "https://doi.org/10.1000/abc", "2026-01-01T00:00:01Z"),
    ("lit_a3", "proj_default", "doi:10.1000/Abc", "2026-01-01T00:00:03Z"),
    # Same created_at: the id breaks the tie.
    ("lit_t2", "proj_default", "10.1/t", "2026-01-01T00:00:05Z"),
    ("lit_t1", "proj_default", "10.1/T", "2026-01-01T00:00:05Z"),
    ("lit_solo", "proj_default", "10.1/Solo", "2026-01-01T00:00:06Z"),
    # No DOI after normalisation: never held, never reported.
    ("lit_empty", "proj_default", "", "2026-01-01T00:00:07Z"),
    ("lit_label", "proj_default", "doi:", "2026-01-01T00:00:08Z"),
    ("lit_none", "proj_default", None, "2026-01-01T00:00:09Z"),
    # The same DOI in another project is that project's own record.
    ("lit_b1", "prj_other", "10.1000/abc", "2026-01-01T00:00:10Z"),
]
EXPECTED_SHADOW = {
    "lit_a1": None,
    "lit_a2": "10.1000/abc",
    "lit_a3": None,
    "lit_t2": None,
    "lit_t1": "10.1/t",
    "lit_solo": "10.1/solo",
    "lit_empty": None,
    "lit_label": None,
    "lit_none": None,
    "lit_b1": "10.1000/abc",
}


@pytest_asyncio.fixture
async def upgraded(tmp_path, monkeypatch):
    """A 063 database with legacy literature, upgraded to 064."""
    source = Path(__file__).parents[2] / "rka/db/migrations"
    before = tmp_path / "migrations"
    before.mkdir()
    for migration in source.glob("*.sql"):
        if not migration.name.startswith("._") and int(migration.name.split("_", 1)[0]) <= 63:
            shutil.copy2(migration, before / migration.name)
    monkeypatch.setattr(Database, "_migrations_directory", staticmethod(lambda: before))
    db = Database(str(tmp_path / "legacy.db"))
    await db.connect()
    try:
        await db.initialize_schema()
        await db.initialize_phase2_schema()
        await db.execute("INSERT INTO projects (id, name) VALUES ('prj_other', 'Other')")
        for lit_id, project, doi, created in LEGACY:
            await db.execute(
                """INSERT INTO literature (id, title, doi, project_id, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                [lit_id, f"Title of {lit_id}", doi, project, created, created],
            )
        await db.commit()
        rows_before = {
            row["id"]: dict(row) for row in await db.fetchall("SELECT * FROM literature")
        }
        events_before = (await db.fetchone("SELECT count(*) AS n FROM change_events"))["n"]

        shutil.copy2(source / MIGRATION, before / MIGRATION)
        await db.initialize_schema()
        yield db, rows_before, events_before
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_no_record_is_merged_deleted_or_rewritten(upgraded):
    db, rows_before, events_before = upgraded
    after = {row["id"]: dict(row) for row in await db.fetchall("SELECT * FROM literature")}
    assert set(after) == set(rows_before)
    for lit_id, old in rows_before.items():
        assert {key: after[lit_id][key] for key in old} == old  # doi, updated_at, ...
    # Backfilling the derived column is not a change to any research record.
    assert (await db.fetchone("SELECT count(*) AS n FROM change_events"))["n"] == events_before


@pytest.mark.asyncio
async def test_the_oldest_of_each_group_holds_the_normalised_doi(upgraded):
    db, _rows, _events = upgraded
    rows = await db.fetchall("SELECT id, doi_normalized FROM literature")
    assert {row["id"]: row["doi_normalized"] for row in rows} == EXPECTED_SHADOW


@pytest.mark.asyncio
async def test_the_unique_index_moves_to_the_normalised_doi(upgraded):
    db, _rows, events_before = upgraded
    indexes = {
        row["name"]: row["sql"]
        for row in await db.fetchall(
            "SELECT name, sql FROM sqlite_master WHERE type = 'index' AND tbl_name = 'literature'"
        )
    }
    # The exact-spelling index stays for writers that bypass the services.
    assert "UNIQUE" in indexes["idx_literature_project_doi"]
    assert "UNIQUE" in indexes["idx_literature_project_doi_normalized"]
    assert "WHERE doi_normalized IS NULL" in indexes["idx_literature_unassigned_doi"]
    with pytest.raises(sqlite3.IntegrityError, match=r"literature\.project_id, literature\.doi$"):
        await db.execute(
            "INSERT INTO literature (id, title, doi, project_id) "
            "VALUES ('lit_raw', 'Raw copy', '10.1000/ABC', 'proj_default')"
        )
    # The suspended change-ledger trigger is back.
    await db.execute("UPDATE literature SET title = 'Renamed' WHERE id = 'lit_solo'")
    await db.commit()
    assert (await db.fetchone("SELECT count(*) AS n FROM change_events"))["n"] == events_before + 1
    # A second start applies nothing.
    assert await db.run_migrations() == 0
    ledger = await db.fetchall(
        "SELECT filename FROM schema_migrations WHERE filename = ?", [MIGRATION]
    )
    assert len(ledger) == 1


@pytest.mark.asyncio
async def test_pending_maintenance_reports_the_collisions(upgraded):
    db, _rows, _events = upgraded
    manifest = await MaintenanceService(db, project_id="proj_default").get_pending_maintenance()
    category = manifest["categories"]["literature_doi_collisions"]
    assert category["count"] == category["category_total"] == 3
    assert category["collisions"] == [
        {
            "id": "lit_t2",
            "doi": "10.1/t",
            "doi_normalized": "10.1/t",
            "held_by": "lit_t1",
            "held_by_doi": "10.1/T",
        },
        {
            "id": "lit_a1",
            "doi": "10.1000/ABC",
            "doi_normalized": "10.1000/abc",
            "held_by": "lit_a2",
            "held_by_doi": "https://doi.org/10.1000/abc",
        },
        {
            "id": "lit_a3",
            "doi": "doi:10.1000/Abc",
            "doi_normalized": "10.1000/abc",
            "held_by": "lit_a2",
            "held_by_doi": "https://doi.org/10.1000/abc",
        },
    ]
    assert category["ids"] == ["lit_t2", "lit_a1", "lit_a3"]
    summary = await MaintenanceService(db, project_id="proj_default").get_backlog_summary()
    assert summary["total_items"] >= 3
    other = await MaintenanceService(db, project_id="prj_other").get_pending_maintenance()
    assert other["categories"]["literature_doi_collisions"]["count"] == 0

    page = await MaintenanceService(db, project_id="proj_default").get_pending_maintenance(
        limit=2, offset=2
    )
    assert page["categories"]["literature_doi_collisions"]["ids"] == ["lit_a3"]


@pytest.mark.asyncio
async def test_writes_against_collided_records(upgraded):
    db, _rows, _events = upgraded
    service = LiteratureService(db, project_id="proj_default")

    # A new spelling of a collided DOI is refused, naming the holder.
    with pytest.raises(LiteratureConflictError) as caught:
        await service.create(LiteratureCreate(title="New", doi="10.1000/aBc"))
    assert caught.value.existing_id == "lit_a2"

    # A collided record stays editable while it keeps its DOI unchanged...
    edited = await service.update(
        "lit_a1", LiteratureUpdate(title="Edited", doi="10.1000/ABC", notes="kept apart")
    )
    assert (edited.title, edited.doi) == ("Edited", "10.1000/ABC")
    # ...but cannot move onto the holder's DOI in a new spelling.
    with pytest.raises(LiteratureConflictError) as caught:
        await service.update("lit_a1", LiteratureUpdate(doi="10.1000/abc"))
    assert caught.value.existing_id == "lit_a2"
    # Moving it to a different DOI takes that DOI and ends the collision.
    moved = await service.update("lit_t2", LiteratureUpdate(doi="10.1/t-corrected"))
    assert moved.doi == "10.1/t-corrected"

    # With the holder gone, the unassigned records still block a new copy...
    await db.execute("DELETE FROM literature WHERE id = 'lit_a2'")
    await db.commit()
    with pytest.raises(LiteratureConflictError) as caught:
        await service.create(LiteratureCreate(title="New", doi="10.1000/abc"))
    assert caught.value.existing_id == "lit_a1"  # the oldest unassigned record
    # ...and resaving one's DOI unchanged makes it the holder.
    await service.update("lit_a3", LiteratureUpdate(doi="doi:10.1000/Abc"))
    rows = await db.fetchall(
        "SELECT id, doi_normalized FROM literature WHERE id IN ('lit_a1', 'lit_a3', 'lit_t2')"
    )
    assert {row["id"]: row["doi_normalized"] for row in rows} == {
        "lit_a1": None,
        "lit_a3": "10.1000/abc",
        "lit_t2": "10.1/t-corrected",
    }
    category = (await MaintenanceService(db, project_id="proj_default").get_pending_maintenance())[
        "categories"
    ]["literature_doi_collisions"]
    assert [(c["id"], c["held_by"]) for c in category["collisions"]] == [("lit_a1", "lit_a3")]


@pytest.mark.asyncio
async def test_the_unassigned_record_checks_use_the_partial_index(upgraded):
    # The read before each write and the maintenance report must not scan
    # every literature record of the project.
    db, _rows, _events = upgraded
    from rka.services.maintenance import _UNASSIGNED_DOI_SQL

    queries = [
        """SELECT 1 FROM literature
           WHERE project_id = ? AND doi_normalized IS NULL AND doi IS NOT NULL
             AND rka_normalize_doi(doi) = ? AND id IS NOT ?""",
        f"SELECT COUNT(*) FROM literature l WHERE l.project_id = ? AND {_UNASSIGNED_DOI_SQL}",
    ]
    for query in queries:
        params = ["proj_default", "10.1/x", None][: query.count("?")]
        plan = await db.fetchall(f"EXPLAIN QUERY PLAN {query}", params)
        assert any("idx_literature_unassigned_doi" in row["detail"] for row in plan), plan
