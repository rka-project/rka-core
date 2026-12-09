"""Knowledge packs and normalised literature DOIs (#269).

A pack can carry records that already shared a DOI in different spellings
(kept apart by migration 064). Import keeps every one of them, recomputes
``doi_normalized`` rather than trusting the pack, and leaves the extra
records to pending maintenance, as migration 064 does.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from rka.infra.database import Database
from rka.models.literature import LiteratureCreate, LiteratureUpdate
from rka.models.project import ProjectCreate
from rka.services.knowledge_pack import KnowledgePackService
from rka.services.literature import LiteratureConflictError, LiteratureService
from rka.services.maintenance import MaintenanceService
from rka.services.project import ProjectService
from tests.test_services.test_knowledge_pack import _write_synthetic_pack


async def _make_db(path: Path) -> Database:
    db = Database(str(path))
    await db.connect()
    await db.initialize_schema()
    await db.initialize_phase2_schema()
    return db


async def _import(db: Database, pack_path: Path, project_id: str):
    with open(pack_path, "rb") as pack_file:
        return await KnowledgePackService(db).import_pack(
            pack_file, project_id=project_id, project_name=f"Imported {project_id}"
        )


async def _by_title(db: Database, project_id: str) -> dict[str, dict]:
    rows = await db.fetchall(
        "SELECT title, doi, doi_normalized FROM literature WHERE project_id = ?", [project_id]
    )
    return {row["title"]: dict(row) for row in rows}


def _lit(suffix: str, title: str, doi: str | None, created_at: str, **extra) -> dict:
    return {
        "id": f"lit_01K{suffix:0>23}",
        "project_id": "proj_pack_src",
        "title": title,
        "doi": doi,
        "status": "to_read",
        "created_at": created_at,
        "updated_at": created_at,
        **extra,
    }


@pytest.mark.asyncio
async def test_a_project_with_collided_records_round_trips_intact(tmp_path: Path):
    db = await _make_db(tmp_path / "round-trip.db")
    try:
        await ProjectService(db).create_project(
            ProjectCreate(id="proj_src", name="Source"), actor="system"
        )
        # As migration 064 can leave a project: the holder is not the oldest
        # record (the original holder was removed, then this one resaved).
        for lit_id, doi, normalized, created in (
            ("lit_old", "10.1000/ABC", None, "2026-01-01T00:00:01Z"),
            ("lit_holder", "https://doi.org/10.1000/abc", "10.1000/abc", "2026-01-01T00:00:02Z"),
            ("lit_new", "doi:10.1000/abc", None, "2026-01-01T00:00:03Z"),
            ("lit_solo", "10.1000/solo", "10.1000/solo", "2026-01-01T00:00:04Z"),
        ):
            await db.execute(
                """INSERT INTO literature
                   (id, title, doi, doi_normalized, project_id, created_at, updated_at)
                   VALUES (?, ?, ?, ?, 'proj_src', ?, ?)""",
                [lit_id, lit_id, doi, normalized, created, created],
            )
        await db.commit()
        source = await _by_title(db, "proj_src")

        pack_path, _ = await KnowledgePackService(db, project_id="proj_src").export_pack()
        result = await _import(db, Path(pack_path), "proj_clone")

        assert result.imported_counts["literature"] == 4
        assert await _by_title(db, "proj_clone") == source
        category = (
            await MaintenanceService(db, project_id="proj_clone").get_pending_maintenance()
        )["categories"]["literature_doi_collisions"]
        assert sorted(c["doi"] for c in category["collisions"]) == [
            "10.1000/ABC",
            "doi:10.1000/abc",
        ]
        holder = await db.fetchone(
            "SELECT id FROM literature WHERE project_id = 'proj_clone' AND title = 'lit_holder'"
        )
        assert {c["held_by"] for c in category["collisions"]} == {holder["id"]}
        with pytest.raises(LiteratureConflictError) as caught:
            await LiteratureService(db, project_id="proj_clone").create(
                LiteratureCreate(title="Again", doi="10.1000/Abc")
            )
        assert caught.value.existing_id == holder["id"]
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_a_pack_without_normalised_dois_gets_them_oldest_first(tmp_path: Path):
    # Packs exported before migration 064 have no doi_normalized key.
    pack_path = tmp_path / "old.rka-pack.zip"
    _write_synthetic_pack(
        pack_path,
        source_project_id="proj_pack_src",
        source_project_name="Old pack",
        tables={
            "literature": [
                _lit("1", "Newer", "https://doi.org/10.1000/OLD", "2026-01-02T00:00:00Z"),
                _lit("2", "Older", "10.1000/old", "2026-01-01T00:00:00Z"),
                _lit("3", "Label only", "doi:", "2026-01-01T00:00:00Z"),
                _lit("4", "No DOI", None, "2026-01-01T00:00:00Z"),
            ]
        },
    )
    db = await _make_db(tmp_path / "old-pack.db")
    try:
        await _import(db, pack_path, "proj_old")
        rows = await _by_title(db, "proj_old")
        assert {title: row["doi_normalized"] for title, row in rows.items()} == {
            "Newer": None,
            "Older": "10.1000/old",
            "Label only": None,
            "No DOI": None,
        }
        assert rows["Newer"]["doi"] == "https://doi.org/10.1000/OLD"
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_a_pack_cannot_choose_its_own_normalised_dois(tmp_path: Path):
    # Untrusted values are recomputed: a value that is not the row's own
    # normalised DOI marks nothing, and of two rows marking one group only the
    # oldest keeps it.
    pack_path = tmp_path / "forged.rka-pack.zip"
    _write_synthetic_pack(
        pack_path,
        source_project_id="proj_pack_src",
        source_project_name="Forged pack",
        tables={
            "literature": [
                _lit("1", "Wrong", "10.1000/x", "2026-01-01T00:00:00Z", doi_normalized="10.9/y"),
                _lit(
                    "2", "Second", "10.1000/Z", "2026-01-02T00:00:00Z", doi_normalized="10.1000/z"
                ),
                _lit(
                    "3",
                    "First",
                    "doi:10.1000/z",
                    "2026-01-01T00:00:00Z",
                    doi_normalized="10.1000/z",
                ),
            ]
        },
    )
    db = await _make_db(tmp_path / "forged.db")
    try:
        await _import(db, pack_path, "proj_forged")
        rows = await _by_title(db, "proj_forged")
        assert {title: row["doi_normalized"] for title, row in rows.items()} == {
            "Wrong": None,
            "Second": None,
            "First": "10.1000/z",
        }
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_a_group_without_a_holder_round_trips_without_one(tmp_path: Path):
    # A project reaches this state when a group's holder changes its DOI or
    # is removed: the kept records stay unassigned until one is resaved.
    db = await _make_db(tmp_path / "holderless.db")
    try:
        await ProjectService(db).create_project(
            ProjectCreate(id="proj_src", name="Source"), actor="system"
        )
        service = LiteratureService(db, project_id="proj_src")
        holder = await service.create(LiteratureCreate(title="Holder", doi="10.1000/abc"))
        await db.execute(
            """INSERT INTO literature (id, title, doi, project_id, created_at, updated_at)
               VALUES ('lit_kept', 'Kept', '10.1000/ABC', 'proj_src',
                       '2020-01-01T00:00:00Z', '2020-01-01T00:00:00Z')"""
        )
        await db.commit()
        await service.update(holder.id, LiteratureUpdate(doi="10.2/other"))
        source = await _by_title(db, "proj_src")
        assert source["Kept"]["doi_normalized"] is None

        pack_path, _ = await KnowledgePackService(db, project_id="proj_src").export_pack()
        await _import(db, Path(pack_path), "proj_clone")
        assert await _by_title(db, "proj_clone") == source
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_spellings_differing_only_in_whitespace_are_two_stored_values(tmp_path: Path):
    # The exact index compares stored values, so a project can hold both;
    # its pack must import. They are one DOI once normalised.
    pack_path = tmp_path / "spaces.rka-pack.zip"
    _write_synthetic_pack(
        pack_path,
        source_project_id="proj_pack_src",
        source_project_name="Spaces pack",
        tables={
            "literature": [
                _lit("1", "Bare", "10.1/x", "2026-01-01T00:00:00Z"),
                _lit("2", "Padded", "10.1/x ", "2026-01-02T00:00:00Z"),
            ]
        },
    )
    db = await _make_db(tmp_path / "spaces.db")
    try:
        await _import(db, pack_path, "proj_spaces")
        rows = await _by_title(db, "proj_spaces")
        assert {title: (row["doi"], row["doi_normalized"]) for title, row in rows.items()} == {
            "Bare": ("10.1/x", "10.1/x"),
            "Padded": ("10.1/x ", None),
        }
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_a_pack_repeating_one_spelling_is_still_refused(tmp_path: Path):
    pack_path = tmp_path / "repeat.rka-pack.zip"
    _write_synthetic_pack(
        pack_path,
        source_project_id="proj_pack_src",
        source_project_name="Repeat pack",
        tables={
            "literature": [
                _lit("1", "One", "10.1000/same", "2026-01-01T00:00:00Z"),
                _lit("2", "Two", "10.1000/same", "2026-01-02T00:00:00Z"),
            ]
        },
    )
    db = await _make_db(tmp_path / "repeat.db")
    try:
        with pytest.raises(ValueError, match="duplicate literature DOI"):
            await _import(db, pack_path, "proj_repeat")
        assert await db.fetchone("SELECT id FROM projects WHERE id = 'proj_repeat'") is None
    finally:
        await db.close()
