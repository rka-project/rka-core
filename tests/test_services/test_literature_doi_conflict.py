"""LiteratureService refuses a held DOI with LiteratureConflictError (#263).

The conflict is detected from the INSERT/UPDATE itself, inside the write
transaction, so nothing the create or update wrote before or after it
(tags, links, FTS rows, enrichment jobs, events, audit rows) survives.
"""

from __future__ import annotations

import asyncio
import hashlib
import sqlite3
from pathlib import Path

import pytest

from rka.infra.database import Database
from rka.infra.embeddings import EmbeddingService
from rka.models.literature import LiteratureCreate, LiteratureUpdate
from rka.services.literature import LiteratureConflictError, LiteratureService

TABLES = (
    "literature",
    "tags",
    "entity_links",
    "fts_literature",
    "jobs",
    "events",
    "audit_log",
)


class _Embeddings(EmbeddingService):
    """Truthy embeddings so create/update enqueue enrichment jobs."""

    def __init__(self, db: Database):
        super().__init__(model_name="dummy-embed", db=db)

    async def embed_document(self, text: str) -> list[float]:
        digest = hashlib.sha256(text.encode()).digest()
        return [digest[i % len(digest)] / 255.0 for i in range(self.dim)]


async def _counts(db: Database) -> dict[str, int]:
    return {
        table: (await db.fetchone(f"SELECT count(*) AS n FROM {table}"))["n"] for table in TABLES
    }


@pytest.fixture
def service(db):
    return LiteratureService(db, embeddings=_Embeddings(db))


@pytest.mark.asyncio
async def test_conflicting_create_raises_and_persists_nothing(service, db):
    holder = await service.create(
        LiteratureCreate(title="Holder", doi="10.1000/held", tags=["one"], added_by="pi")
    )
    before = await _counts(db)
    assert before["jobs"] >= 1 and before["tags"] >= 1  # the fixture exercises both

    with pytest.raises(LiteratureConflictError) as caught:
        await service.create(
            LiteratureCreate(
                title="Duplicate", doi="10.1000/held", tags=["two", "three"], added_by="pi"
            )
        )
    assert caught.value.existing_id == holder.id
    assert caught.value.doi == "10.1000/held"
    assert caught.value.project_id == service.project_id
    assert holder.id in str(caught.value)
    assert isinstance(caught.value.__cause__, sqlite3.IntegrityError)
    assert await _counts(db) == before


@pytest.mark.asyncio
async def test_conflicting_update_raises_and_persists_nothing(service, db):
    holder = await service.create(LiteratureCreate(title="Holder", doi="10.1000/held"))
    mover = await service.create(LiteratureCreate(title="Mover", doi="10.1000/own", tags=["kept"]))
    before = await _counts(db)

    # Tags are written before the UPDATE and a title change enqueues jobs and
    # syncs FTS after it: all of it must roll back with the conflict.
    with pytest.raises(LiteratureConflictError) as caught:
        await service.update(
            mover.id,
            LiteratureUpdate(doi="10.1000/held", title="Renamed", tags=["replaced"]),
            actor="pi",
        )
    assert caught.value.existing_id == holder.id
    assert await _counts(db) == before
    after = await service.get(mover.id)
    assert (after.doi, after.title, after.tags) == ("10.1000/own", "Mover", ["kept"])


@pytest.mark.asyncio
async def test_update_keeping_its_own_doi_is_not_a_conflict(service):
    entry = await service.create(LiteratureCreate(title="Entry", doi="10.1000/own"))
    updated = await service.update(entry.id, LiteratureUpdate(doi="10.1000/own", notes="n"))
    assert updated.notes == "n"


@pytest.mark.asyncio
async def test_a_non_doi_integrity_error_on_update_is_raised_unchanged(service, db):
    # A CHECK failure in the same statement as a DOI change is not a conflict.
    entry = await service.create(LiteratureCreate(title="Entry"))
    bad = LiteratureUpdate.model_construct(doi="10.1000/free", status="bogus")
    with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed") as caught:
        await service.update(entry.id, bad)
    assert not isinstance(caught.value, LiteratureConflictError)
    assert (await service.get(entry.id)).doi is None


@pytest.mark.asyncio
async def test_a_non_doi_integrity_error_on_create_is_raised_unchanged(service, monkeypatch):
    import rka.services.literature as literature_module

    entry = await service.create(LiteratureCreate(title="Entry", doi="10.1000/held"))
    monkeypatch.setattr(literature_module, "generate_id", lambda _kind: entry.id)
    with pytest.raises(sqlite3.IntegrityError, match="literature.id"):
        await service.create(LiteratureCreate(title="Same id", doi="10.1000/free"))


@pytest.mark.asyncio
async def test_concurrent_creates_on_two_connections(tmp_path: Path):
    """Two connections to one file, as the API and another process would be.

    SQLite serialises the two write transactions (BEGIN IMMEDIATE), so this
    shows the outcome of a race (one entry, one conflict naming it), not an
    interleaving inside one transaction.
    """
    path = str(tmp_path / "race.db")
    first_db = Database(path)
    await first_db.connect()
    await first_db.initialize_schema()
    second_db = Database(path)
    await second_db.connect()
    try:
        services = [LiteratureService(first_db), LiteratureService(second_db)]
        results = await asyncio.gather(
            *(
                svc.create(LiteratureCreate(title=f"Racer {n}", doi="10.1000/race"))
                for n, svc in enumerate(services)
            ),
            return_exceptions=True,
        )
        created = [r for r in results if not isinstance(r, BaseException)]
        conflicts = [r for r in results if isinstance(r, LiteratureConflictError)]
        assert len(created) == 1 and len(conflicts) == 1, results
        assert conflicts[0].existing_id == created[0].id
        rows = await first_db.fetchall("SELECT id FROM literature WHERE doi = '10.1000/race'")
        assert [row["id"] for row in rows] == [created[0].id]
    finally:
        await second_db.close()
        await first_db.close()
