"""record_literature / update_literature: a held DOI is a structured tool error (#263).

The backend answers 409 with ``existing_id`` and ``doi``; the MCP result is
``isError`` with a ``literature_doi_conflict`` body carrying both, so an agent
can switch to updating the existing entry. Exercised through the MCP protocol
against the real REST app on SQLite.
"""

from __future__ import annotations

import json

import httpx
import pytest
import pytest_asyncio
from mcp import types

import rka.mcp.server as server
from rka.api.app import create_app
from rka.config import RKAConfig
from tests.test_mcp.protocol_call import call_tool
from tests.test_mcp.shared_patch import patch_shared


@pytest_asyncio.fixture
async def api(db, tmp_path, monkeypatch):
    config = RKAConfig(data_dir=tmp_path / "data", embeddings_enabled=False, llm_enabled=False)
    app = create_app(config)
    app.state.db = db
    app.state.config = config
    app.state.llm = None
    app.state.embeddings = None

    def client(project_id=None):
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://isolated.test",
            headers={"X-RKA-Project": project_id or "proj_default"},
        )

    patch_shared(monkeypatch, "_client", client)
    return client


async def execute(**arguments) -> types.CallToolResult:
    return await call_tool(
        server.mcp, "rka_execute", {"args": {"project_id": "proj_default", **arguments}}
    )


def text_of(result: types.CallToolResult) -> str:
    return "\n".join(b.text for b in result.content if isinstance(b, types.TextContent))


def error_body(result: types.CallToolResult) -> dict:
    assert result.is_error, text_of(result)
    text = text_of(result)
    return json.loads(text[text.index("{") :])


async def _record(**fields) -> types.CallToolResult:
    return await execute(operation="record_literature", **fields)


def _created_id(result: types.CallToolResult) -> str:
    assert not result.is_error, text_of(result)
    text = text_of(result)
    assert text.startswith("Created lit_"), text
    return text.split()[1].rstrip(":")


@pytest.mark.asyncio
async def test_recording_a_held_doi_is_a_tool_error_with_the_existing_id(api, db):
    existing_id = _created_id(await _record(title="First", doi="10.1000/mcp"))
    body = error_body(await _record(title="Second", doi="10.1000/mcp"))
    assert body["error"] == "literature_doi_conflict"
    assert body["existing_id"] == existing_id
    assert body["doi"] == "10.1000/mcp"
    assert existing_id in body["message"]
    assert "operation='update_literature'" in body["message"]
    rows = await db.fetchall("SELECT id FROM literature")
    assert [row["id"] for row in rows] == [existing_id]


@pytest.mark.asyncio
async def test_updating_onto_a_held_doi_is_a_tool_error(api, db):
    holder = _created_id(await _record(title="Holder", doi="10.1000/held"))
    mover = _created_id(await _record(title="Mover", doi="10.1000/own"))
    body = error_body(await execute(operation="update_literature", id=mover, doi="10.1000/held"))
    assert body["error"] == "literature_doi_conflict"
    assert body["existing_id"] == holder
    assert body["doi"] == "10.1000/held"
    row = await db.fetchone("SELECT doi FROM literature WHERE id = ?", [mover])
    assert row["doi"] == "10.1000/own"


@pytest.mark.asyncio
async def test_other_failures_are_not_reported_as_doi_conflicts(api):
    result = await execute(operation="update_literature", id="lit_missing", title="x")
    assert result.is_error
    assert "literature_doi_conflict" not in text_of(result)
    assert "404" in text_of(result)


@pytest.mark.asyncio
async def test_a_search_import_reads_the_real_409_as_already_present(api):
    # The search handlers' import step against the real backend, not a mock.
    from rka.mcp.handlers.academic_search import _add_search_result

    body = {"title": "Searched", "doi": "10.1000/search", "added_by": "import"}
    status, lit_id = await _add_search_result("proj_default", body)
    assert status == "added"
    assert await _add_search_result("proj_default", body) == ("present", lit_id)


@pytest.mark.parametrize("existing_id", [None, "", 7], ids=["absent", "empty", "not-a-string"])
@pytest.mark.asyncio
async def test_a_409_without_a_usable_existing_id_takes_the_ordinary_error_path(
    monkeypatch, existing_id
):
    # The literature handlers and the search import read the 409 the same way:
    # without a holder to name there is no conflict advice, and no id='None'.
    body = {"error": "literature_doi_conflict", "detail": "DOI held", "doi": "10.1000/x"}
    if existing_id is not None:
        body["existing_id"] = existing_id

    def client(project_id=None):
        return httpx.AsyncClient(
            transport=httpx.MockTransport(lambda request: httpx.Response(409, json=body)),
            base_url="http://isolated.test",
        )

    patch_shared(monkeypatch, "_client", client)
    for result in (
        await _record(title="Second", doi="10.1000/x"),
        await execute(operation="update_literature", id="lit_any", doi="10.1000/x"),
    ):
        assert result.is_error
        text = text_of(result)
        assert "409" in text
        assert "update_literature', id=" not in text
        assert '"existing_id"' not in text

    from rka.mcp.handlers.academic_search import _add_search_result

    status, reason = await _add_search_result("proj_default", {"title": "T", "doi": "10.1000/x"})
    assert status == "failed"
    assert reason.startswith("HTTP 409")


@pytest.mark.asyncio
async def test_a_spelling_variant_of_a_held_doi_is_the_same_tool_error(api, db):
    # #269: the MCP path reaches the same normalised comparison as REST.
    existing_id = _created_id(await _record(title="First", doi="10.1000/MCP-Case"))
    body = error_body(await _record(title="Second", doi="https://doi.org/10.1000/mcp-case"))
    assert body["error"] == "literature_doi_conflict"
    assert body["existing_id"] == existing_id
    assert body["doi"] == "https://doi.org/10.1000/mcp-case"
    mover = _created_id(await _record(title="Mover", doi="10.1000/own"))
    body = error_body(
        await execute(operation="update_literature", id=mover, doi="doi:10.1000/MCP-CASE")
    )
    assert body["existing_id"] == existing_id
    rows = await db.fetchall("SELECT id, doi FROM literature ORDER BY created_at, id")
    assert {row["id"]: row["doi"] for row in rows} == {
        existing_id: "10.1000/MCP-Case",
        mover: "10.1000/own",
    }


@pytest.mark.asyncio
async def test_a_search_import_of_a_variant_reads_as_already_present(api):
    from rka.mcp.handlers.academic_search import _add_search_result

    status, lit_id = await _add_search_result(
        "proj_default", {"title": "Searched", "doi": "10.1000/Variant", "added_by": "import"}
    )
    assert status == "added"
    variant = {
        "title": "Searched",
        "doi": "https://dx.doi.org/10.1000/variant",
        "added_by": "import",
    }
    assert await _add_search_result("proj_default", variant) == ("present", lit_id)


@pytest.mark.asyncio
async def test_pending_maintenance_lists_records_kept_apart_by_migration_064(api, db):
    # As migration 064 leaves records that already collided: one holder, the
    # other kept with no normalised DOI.
    holder = _created_id(await _record(title="Holder", doi="10.1000/Kept"))
    await db.execute(
        """INSERT INTO literature (id, title, doi, project_id)
           VALUES ('lit_kept_apart', 'Legacy copy', 'https://doi.org/10.1000/kept', 'proj_default')"""
    )
    await db.commit()
    result = await call_tool(
        server.mcp,
        "rka_query",
        {"args": {"operation": "pending_maintenance", "project_id": "proj_default"}},
    )
    text = text_of(result)
    assert not result.is_error, text
    assert "lit_kept_apart" in text
    assert f"held by {holder} as '10.1000/Kept'" in text
    assert "PI decision" in text
    # The kept record still blocks a further copy, naming the holder.
    body = error_body(await _record(title="Third", doi="doi:10.1000/KEPT"))
    assert body["existing_id"] == holder
