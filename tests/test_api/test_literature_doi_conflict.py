"""A DOI already in the project's library is a 409, never a 500 (#263).

``idx_literature_project_doi_normalized`` (migration 064, #269; before it
``idx_literature_project_doi``) makes a DOI unique per project. Before #263 both ``POST /api/literature`` and a ``PUT`` that moved
an entry onto a held DOI let the ``IntegrityError`` escape as a bare 500.
"""

from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path

import httpx
import pytest
import pytest_asyncio

import rka.services.literature as literature_module
from rka.api.app import create_app
from rka.config import RKAConfig

PROJECT = {"X-RKA-Project": "proj_default"}


@pytest_asyncio.fixture
async def client(tmp_path: Path):
    config = RKAConfig(
        project_dir=tmp_path,
        db_path=Path("doi_conflict.db"),
        llm_enabled=False,
        embeddings_enabled=False,
    )
    app = create_app(config)
    async with app.router.lifespan_context(app):
        # An unhandled exception must come back as the 500 a client would see,
        # not be re-raised into the test.
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver", headers=PROJECT
        ) as c:
            yield c


async def _create(client: httpx.AsyncClient, **body) -> httpx.Response:
    return await client.post("/api/literature", json={"title": "A paper", **body})


def _assert_doi_conflict(response: httpx.Response, *, existing_id: str, doi: str) -> None:
    assert response.status_code == 409, response.text
    body = response.json()
    assert body == {
        "error": "literature_doi_conflict",
        "detail": body["detail"],
        "existing_id": existing_id,
        "doi": doi,
    }
    assert isinstance(body["detail"], str)
    assert existing_id in body["detail"]


class TestCreate:
    @pytest.mark.asyncio
    async def test_duplicate_doi_is_409_naming_the_existing_entry(self, client):
        first = await _create(client, doi="10.1000/dup")
        assert first.status_code == 201, first.text
        second = await _create(client, title="Another title", doi="10.1000/dup")
        _assert_doi_conflict(second, existing_id=first.json()["id"], doi="10.1000/dup")
        listed = (await client.get("/api/literature")).json()
        assert [row["id"] for row in listed] == [first.json()["id"]]

    @pytest.mark.asyncio
    async def test_same_doi_in_another_project_is_created(self, client):
        other = await client.post("/api/projects", json={"name": "Other project"})
        assert other.status_code == 200, other.text
        first = await _create(client, doi="10.1000/shared")
        second = await client.post(
            "/api/literature",
            json={"title": "A paper", "doi": "10.1000/shared"},
            headers={"X-RKA-Project": other.json()["id"]},
        )
        assert first.status_code == 201 and second.status_code == 201, second.text

    @pytest.mark.asyncio
    async def test_entries_without_doi_never_conflict(self, client):
        first = await _create(client)
        second = await _create(client)
        assert first.status_code == 201 and second.status_code == 201
        assert first.json()["doi"] is None and second.json()["doi"] is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "variant",
        [
            "10.1000/case",
            "10.1000/CASE",
            "https://doi.org/10.1000/Case",
            "http://dx.doi.org/10.1000/case",
            "DOI: 10.1000/case",
            "  10.1000/Case\n",
        ],
    )
    async def test_a_spelling_variant_of_a_held_doi_is_409(self, client, variant):
        # #269: case, whitespace and resolver/label prefixes name the same DOI.
        first = await _create(client, doi="10.1000/Case")
        assert first.status_code == 201, first.text
        assert first.json()["doi"] == "10.1000/Case"  # stored as written
        second = await _create(client, title="Variant", doi=variant)
        _assert_doi_conflict(second, existing_id=first.json()["id"], doi=variant)
        if variant != "10.1000/Case":
            assert "'10.1000/Case'" in second.json()["detail"]  # the stored spelling
        listed = (await client.get("/api/literature")).json()
        assert [row["id"] for row in listed] == [first.json()["id"]]

    @pytest.mark.asyncio
    async def test_a_doi_that_normalises_to_nothing_conflicts_only_exactly(self, client):
        # No normalised DOI, so only the exact-spelling index applies, as
        # before #269: a repeat is a 409, another empty spelling is not.
        first = await _create(client, doi="https://doi.org/")
        assert first.status_code == 201, first.text
        again = await _create(client, doi="https://doi.org/")
        _assert_doi_conflict(again, existing_id=first.json()["id"], doi="https://doi.org/")
        for other in ("doi:", "", "DOI:"):
            assert (await _create(client, doi=other)).status_code == 201
        blank = await _create(client, doi="")
        assert blank.status_code == 409
        assert blank.json()["doi"] == ""

    @pytest.mark.asyncio
    async def test_concurrent_creates_give_one_201_and_one_409(self, client):
        responses = await asyncio.gather(
            _create(client, title="Racer one", doi="10.1000/race"),
            _create(client, title="Racer two", doi="10.1000/race"),
        )
        statuses = sorted(r.status_code for r in responses)
        assert statuses == [201, 409], [r.text for r in responses]
        created = next(r for r in responses if r.status_code == 201)
        conflict = next(r for r in responses if r.status_code == 409)
        _assert_doi_conflict(conflict, existing_id=created.json()["id"], doi="10.1000/race")

    @pytest.mark.asyncio
    async def test_another_integrity_error_is_not_reported_as_a_doi_conflict(
        self, client, monkeypatch
    ):
        # A primary-key collision on create, with a DOI no entry holds.
        first = await _create(client, doi="10.1000/held")
        monkeypatch.setattr(literature_module, "generate_id", lambda _kind: first.json()["id"])
        response = await _create(client, doi="10.1000/free")
        assert response.status_code == 500
        assert "literature_doi_conflict" not in response.text


class TestUpdate:
    @pytest.mark.asyncio
    async def test_moving_onto_a_held_doi_is_409_and_changes_nothing(self, client):
        holder = (await _create(client, doi="10.1000/held")).json()
        mover = (await _create(client, title="Mover", doi="10.1000/own", tags=["kept"])).json()
        response = await client.put(
            f"/api/literature/{mover['id']}",
            json={"doi": "10.1000/held", "title": "Renamed", "tags": ["replaced"]},
        )
        _assert_doi_conflict(response, existing_id=holder["id"], doi="10.1000/held")
        after = (await client.get(f"/api/literature/{mover['id']}")).json()
        assert after["doi"] == "10.1000/own"
        assert after["title"] == "Mover"
        assert after["tags"] == ["kept"]

    @pytest.mark.asyncio
    async def test_moving_onto_a_variant_of_a_held_doi_is_409(self, client):
        holder = (await _create(client, doi="10.1000/held")).json()
        mover = (await _create(client, title="Mover", doi="10.1000/own")).json()
        response = await client.put(
            f"/api/literature/{mover['id']}", json={"doi": "https://doi.org/10.1000/HELD"}
        )
        _assert_doi_conflict(response, existing_id=holder["id"], doi="https://doi.org/10.1000/HELD")
        assert (await client.get(f"/api/literature/{mover['id']}")).json()["doi"] == "10.1000/own"

    @pytest.mark.asyncio
    async def test_respelling_its_own_doi_is_200(self, client):
        entry = (await _create(client, doi="10.1000/own")).json()
        response = await client.put(
            f"/api/literature/{entry['id']}", json={"doi": "doi:10.1000/OWN"}
        )
        assert response.status_code == 200, response.text
        assert response.json()["doi"] == "doi:10.1000/OWN"
        again = await _create(client, doi="10.1000/own")
        _assert_doi_conflict(again, existing_id=entry["id"], doi="10.1000/own")

    @pytest.mark.asyncio
    async def test_keeping_its_own_doi_is_200(self, client):
        entry = (await _create(client, doi="10.1000/own")).json()
        response = await client.put(
            f"/api/literature/{entry['id']}", json={"doi": "10.1000/own", "title": "New title"}
        )
        assert response.status_code == 200, response.text
        assert response.json()["title"] == "New title"

    @pytest.mark.asyncio
    async def test_a_doi_held_in_another_project_does_not_block_an_update(self, client):
        other = (await client.post("/api/projects", json={"name": "Elsewhere"})).json()["id"]
        held = await client.post(
            "/api/literature",
            json={"title": "Elsewhere", "doi": "10.1000/elsewhere"},
            headers={"X-RKA-Project": other},
        )
        assert held.status_code == 201
        entry = (await _create(client)).json()
        response = await client.put(
            f"/api/literature/{entry['id']}", json={"doi": "10.1000/elsewhere"}
        )
        assert response.status_code == 200, response.text


class TestOpenApi:
    @pytest.mark.asyncio
    async def test_409_is_declared_on_create_and_update(self, client):
        spec = (await client.get("/openapi.json")).json()
        for path, method in (("/api/literature", "post"), ("/api/literature/{lit_id}", "put")):
            response = spec["paths"][path][method]["responses"]["409"]
            schema = response["content"]["application/json"]["schema"]
            assert schema == {"$ref": "#/components/schemas/LiteratureDoiConflict"}
        conflict = spec["components"]["schemas"]["LiteratureDoiConflict"]
        assert set(conflict["required"]) == {"error", "detail", "existing_id", "doi"}


def test_only_the_doi_index_message_is_a_doi_conflict():
    conn = sqlite3.connect(":memory:")
    conn.executescript(
        """CREATE TABLE literature (
               id TEXT PRIMARY KEY, project_id TEXT, doi TEXT,
               status TEXT CHECK (status IN ('to_read')), doi_normalized TEXT);
           CREATE UNIQUE INDEX idx_literature_project_doi_normalized
               ON literature(project_id, doi_normalized) WHERE doi_normalized IS NOT NULL;
           CREATE UNIQUE INDEX uq_literature_id_project ON literature(id, project_id);
           INSERT INTO literature VALUES ('lit_a', 'p', '10.1/X', 'to_read', '10.1/x');"""
    )
    conn.execute(
        """CREATE UNIQUE INDEX idx_literature_project_doi
           ON literature(project_id, doi) WHERE doi IS NOT NULL"""
    )
    outcomes = {}
    for label, sql in {
        "doi": "INSERT INTO literature VALUES ('lit_b', 'p', '10.1/x', 'to_read', '10.1/x')",
        "exact_doi": "INSERT INTO literature VALUES ('lit_b', 'p', '10.1/X', 'to_read', NULL)",
        "primary_key": "INSERT INTO literature VALUES ('lit_a', 'q', '10.1/y', 'to_read', NULL)",
        "check": "INSERT INTO literature VALUES ('lit_c', 'p', '10.1/z', 'bogus', NULL)",
    }.items():
        with pytest.raises(sqlite3.IntegrityError) as caught:
            conn.execute(sql)
        outcomes[label] = literature_module._is_doi_conflict(caught.value)
    assert outcomes == {"doi": True, "exact_doi": True, "primary_key": False, "check": False}


class TestOtherCreators:
    @pytest.mark.asyncio
    async def test_batch_import_reports_the_conflict_per_entry(self, client):
        entry = {"entity_type": "literature", "data": {"title": "A", "doi": "10.1000/batch"}}
        response = await client.post(
            "/api/import/batch",
            json={"entries": [entry, entry, {"entity_type": "note", "data": {"content": "n"}}]},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert [item["index"] for item in body["imported"]] == [0, 2]
        (error,) = body["errors"]
        assert error["index"] == 1
        assert error["code"] == "literature_doi_conflict"
        assert error["existing_id"] == body["imported"][0]["id"]
        assert error["doi"] == "10.1000/batch"

    @pytest.mark.asyncio
    async def test_bibtex_import_without_skip_reports_the_holder(self, client):
        bibtex = "@article{k, title={T}, doi={10.1000/bib}}"
        first = await client.post("/api/import/bibtex", json={"bibtex": bibtex})
        again = await client.post(
            "/api/import/bibtex", json={"bibtex": bibtex, "skip_duplicates": False}
        )
        assert first.status_code == again.status_code == 200
        (error,) = again.json()["errors"]
        assert error["code"] == "literature_doi_conflict"
        assert error["existing_id"] == first.json()["imported"][0]["id"]

    @pytest.mark.asyncio
    async def test_imports_treat_a_spelling_variant_as_the_held_doi(self, client):
        # #269: the BibTeX preflight and both import paths use the shared
        # normaliser, so a variant is a skip or a per-entry conflict.
        held = (await _create(client, doi="10.1000/Imported")).json()
        bibtex = "@article{k, title={Another title}, doi={https://doi.org/10.1000/imported}}"
        skipped = (await client.post("/api/import/bibtex", json={"bibtex": bibtex})).json()
        assert skipped["imported"] == []
        assert [item["existing_id"] for item in skipped["skipped"]] == [held["id"]]
        refused = (
            await client.post(
                "/api/import/bibtex", json={"bibtex": bibtex, "skip_duplicates": False}
            )
        ).json()
        assert [item["existing_id"] for item in refused["errors"]] == [held["id"]]
        entry = {"entity_type": "literature", "data": {"title": "B", "doi": "DOI:10.1000/IMPORTED"}}
        batch = (await client.post("/api/import/batch", json={"entries": [entry]})).json()
        (error,) = batch["errors"]
        assert (error["code"], error["existing_id"], error["doi"]) == (
            "literature_doi_conflict",
            held["id"],
            "DOI:10.1000/IMPORTED",
        )

    @pytest.mark.asyncio
    async def test_workspace_pdf_metadata_ingest_sends_no_doi_so_cannot_conflict(self, client):
        # The with-content route builds its entry from title/authors/year/
        # abstract only; a DOI in the host's metadata is not stored.
        request = {
            "scan_id": "scn_test",
            "relative_path": "paper.pdf",
            "filename": "paper.pdf",
            "content": "",
            "content_type": "pdf_metadata",
            "metadata": {"title": "Same paper", "doi": "10.1000/pdf"},
            "source": "executor",
        }
        results = [
            (await client.post("/api/workspace/ingest/with-content", json=request)).json()
            for _ in range(2)
        ]
        assert all(r["success"] for r in results), results
        ids = [r["entity_ids"][0] for r in results]
        assert ids[0] != ids[1]
        for lit_id in ids:
            assert (await client.get(f"/api/literature/{lit_id}")).json()["doi"] is None
