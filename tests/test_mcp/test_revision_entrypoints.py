"""End-to-end regressions for project handoffs, with a disposable Core."""

import json
from pathlib import Path

import httpx
import pytest
import pytest_asyncio

from rka.api.app import create_app
from rka.config import RKAConfig
from rka.mcp.operation_args import (
    QueryCheckpointsArgs,
    QueryHealthArgs,
    QueryJournalArgs,
    QueryReviewQueueArgs,
    QueryStatusArgs,
    UpdateStatusArgs,
)
from rka.mcp.verb_dispatch import dispatch_execute_typed, dispatch_query_typed
from tests.test_mcp.shared_patch import patch_shared

HERE = "prj_lab"
OTHER = "prj_other"


@pytest_asyncio.fixture
async def core(tmp_path: Path, monkeypatch):
    app = create_app(
        RKAConfig(
            project_dir=tmp_path,
            db_path=Path("handoffs.db"),
            llm_enabled=False,
            embeddings_enabled=False,
        )
    )
    async with app.router.lifespan_context(app):

        def local(project_id=None):
            return httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://testserver",
                headers={"X-RKA-Project": project_id} if project_id else {},
            )

        patch_shared(monkeypatch, "_client", local)
        async with local(HERE) as client:
            for pid in (HERE, OTHER):
                resp = await client.post("/api/projects", json={"name": pid, "id": pid})
                assert resp.status_code == 200, resp.text
            yield client, app.state.db


async def test_blockers_replacement_round_trips_without_overwriting_other_fields(core):
    client, _ = core
    for pid in (HERE, OTHER):
        result = await dispatch_execute_typed(
            UpdateStatusArgs(project_id=pid, blockers=["First", "Second"], summary="old")
        )
        assert "Status updated" in result
    await dispatch_execute_typed(UpdateStatusArgs(project_id=HERE, summary="new"))
    status = (await client.get("/api/status")).json()
    assert status["blockers"] == "First\nSecond"
    await dispatch_execute_typed(UpdateStatusArgs(project_id=HERE, blockers=[]))
    status = (await client.get("/api/status")).json()
    assert status["blockers"] is None
    assert status["summary"] == "new"
    other = (await client.get("/api/status", headers={"X-RKA-Project": OTHER})).json()
    assert other["blockers"] == "First\nSecond"
    await client.put("/api/status", json={"blockers": "hold"})
    assert (await client.put("/api/status", json={"blockers": None})).json()["blockers"] is None
    assert (await client.put("/api/status", json={"blockers": [23]})).status_code == 422


async def test_all_checkpoints_scoped_and_no_false_blocking(core):
    client, db = core
    for pid, state in [(HERE, "open"), (HERE, "resolved"), (HERE, "dismissed"), (OTHER, "open")]:
        await db.execute(
            "INSERT INTO checkpoints (id,type,description,status,project_id) VALUES (?, 'decision', 'Question', ?, ?)",
            [f"chk_{pid}_{state}", state, pid],
        )
    await db.commit()
    resp = await client.get("/api/checkpoints", params={"status": "all"})
    assert {c["status"] for c in resp.json()} == {"open", "resolved", "dismissed"}
    assert len(resp.json()) == 3
    assert len((await client.get("/api/checkpoints")).json()) == 3
    out = await dispatch_query_typed(
        QueryCheckpointsArgs(project_id=HERE, filters={"status": "all"})
    )
    assert OTHER not in out and out.count("BLOCKING") == 1
    for state in ("open", "resolved", "dismissed"):
        assert f"chk_{HERE}_{state}" in out and f"status={state}" in out
    default = await dispatch_query_typed(QueryCheckpointsArgs(project_id=HERE))
    assert (
        "resolved" not in default and "dismissed" not in default and f"chk_{HERE}_open" in default
    )


@pytest.mark.parametrize("path", ["/api/checkpoints", "/api/review-queue"])
async def test_list_filters_do_not_mask_mistakes(core, path):
    client, _ = core
    for params in (
        {"status": "bogus"},
        {"status": ""},
        {"limit": 0},
        {"limit": -1},
        {"offset": -1},
    ):
        assert (await client.get(path, params=params)).status_code == 422, params


async def test_review_queue_combines_status_type_flag_and_scope(core):
    client, db = core
    for pid in (HERE, OTHER):
        for state in ("pending", "acknowledged", "resolved", "dismissed"):
            for kind in ("claim", "journal"):
                await db.execute(
                    """INSERT INTO review_queue (id, item_type, item_id, flag, status, project_id)
                       VALUES (?, ?, 'item', 'stale_dependency', ?, ?)""",
                    [f"rvw_{pid}_{state}_{kind}", kind, state, pid],
                )
    await db.commit()
    all_claims = await client.get(
        "/api/review-queue", params={"status": "all", "target_type": "claim"}
    )
    assert len(all_claims.json()) == 4
    assert {x["project_id"] for x in all_claims.json()} == {HERE}
    assert {x["item_type"] for x in all_claims.json()} == {"claim"}
    out = await dispatch_query_typed(
        QueryReviewQueueArgs(
            project_id=HERE, filters={"status": "reviewed", "target_type": "claim"}
        )
    )
    assert "journal" not in out and OTHER not in out and "pending_claim" not in out
    for state in ("acknowledged", "resolved", "dismissed"):
        assert f"rvw_{HERE}_{state}_claim" in out and f"status={state}" in out
    pending = await dispatch_query_typed(
        QueryReviewQueueArgs(project_id=HERE, filters={"target_type": "journal"})
    )
    assert "pending_journal" in pending and "_claim" not in pending and "resolved" not in pending
    none = await dispatch_query_typed(
        QueryReviewQueueArgs(project_id=HERE, filters={"status": "all", "flag": "unsupported_link"})
    )
    assert "rvw_" not in none


async def test_supersession_removes_pin_retains_history_and_original_receipt(core):
    client, _ = core
    initial = {
        "content": "Former rule for reports.",
        "pinned": True,
        "source": "brain",
        "request_id": "save-1",
    }
    old = (await client.post("/api/notes", json=initial)).json()
    new = (
        await client.post(
            "/api/notes", json={"content": "Updated rule for reports.", "supersedes": old["id"]}
        )
    ).json()
    retired = (await client.get("/api/notes/" + old["id"])).json()
    assert retired["pinned"] is False and retired["superseded_by"] == new["id"]
    assert (await client.post("/api/notes", json=initial)).json()["pinned"] is True
    assert [x["id"] for x in (await client.get("/api/notes")).json()] == [new["id"]]
    historical = await dispatch_query_typed(
        QueryJournalArgs(project_id=HERE, filters={"status": "superseded"})
    )
    assert old["id"] in historical and new["id"] not in historical
    # A second writer working from the same obsolete base cannot replace the backlink.
    conflict = await client.post(
        "/api/notes", json={"content": "Concurrent edit.", "supersedes": old["id"]}
    )
    assert conflict.status_code == 409
    assert (await client.get("/api/notes/" + old["id"])).json()["superseded_by"] == new["id"]
    foreign = await client.post(
        "/api/notes",
        headers={"X-RKA-Project": OTHER},
        json={"content": "Other", "supersedes": new["id"]},
    )
    assert foreign.status_code == 422
    assert (await client.get("/api/notes", headers={"X-RKA-Project": OTHER})).json() == []


async def test_automatic_context_excludes_inactive_pins_even_on_old_rows(core):
    client, db = core
    ids = []
    for flag in (
        {"status": "superseded"},
        {"confidence": "retracted"},
        {"status": "retracted"},
        {"confidence": "superseded"},
    ):
        resp = await client.post("/api/notes", json={"content": "Old density principle.", **flag})
        ids.append(resp.json()["id"])
    await db.execute("UPDATE journal SET pinned=1 WHERE project_id=?", [HERE])
    await db.commit()
    live = (
        await client.post("/api/notes", json={"content": "New density principle.", "pinned": True})
    ).json()
    for body in ({}, {"topic": "density"}):
        resp = await client.post("/api/context", json=body)
        assert resp.status_code == 200
        assert live["id"] in resp.json()["sources"]
        assert not set(ids).intersection(resp.json()["sources"])
    assert all(
        note["id"] not in ids for note in (await client.get("/api/notes")).json() if note["pinned"]
    )


async def test_mcp_status_reports_the_timestamp(core):
    client, _ = core
    timestamp = (await client.get("/api/status")).json()["updated_at"]
    assert timestamp in await dispatch_query_typed(QueryStatusArgs(project_id=HERE))


async def test_draft_is_available_for_deliberation_without_displacing_live_guidance(core):
    client, _ = core
    live = (
        await client.post(
            "/api/notes", json={"content": "Keep definition of reach.", "pinned": True}
        )
    ).json()
    tentative = {
        "content": "Consider removing the definition of reach.",
        "status": "draft",
        "pinned": True,
    }
    draft = (await client.post("/api/notes", json=tentative)).json()
    ranked = (
        await client.post("/api/search", json={"query": "reach", "entity_types": ["journal"]})
    ).json()
    assert ranked[0]["entity_id"] == live["id"]
    row = next(hit for hit in ranked if hit["entity_id"] == draft["id"])
    assert row["currentness"]["is_current"] is False
    assert "status:draft" in row["currentness"]["reasons"]
    for params in ({}, {"topic": "reach"}):
        report = (await client.post("/api/context", json=params)).json()
        assert live["id"] in report["sources"]
        assert draft["id"] not in report["sources"]
    explicit = (await client.post("/api/context", json={"anchor_aware_ids": [draft["id"]]})).json()
    assert any(draft["id"] in e and "[DRAFT]" in e for e in explicit["entries"])
    for changes in ({"status": "draft"}, {"status": "retracted"}, {"confidence": "superseded"}):
        response = await client.post(
            "/api/notes",
            json={"content": "Tentative alternative.", "supersedes": live["id"], **changes},
        )
        assert response.status_code == 409
    current = (await client.get("/api/notes/" + live["id"])).json()
    assert current["pinned"] and current["status"] == "active" and not current["superseded_by"]


@pytest.mark.parametrize(
    ("index", "available", "expected"),
    [
        ("failed", False, "degraded"),
        ("partial", True, "degraded"),
        ("reindexing", False, "degraded"),
        ("ready", True, "healthy"),
        ("ready", False, "degraded"),
        (None, False, "healthy"),
    ],
)
async def test_mcp_health_distinguishes_liveness_from_index_readiness(
    monkeypatch, index, available, expected
):
    def response(request):
        assert "X-RKA-Project" not in request.headers
        if request.url.path == "/api/capabilities":
            return httpx.Response(
                200,
                json={
                    "embedding": {
                        "index_status": index,
                        "available": available,
                        "search_mode": "hybrid" if available else "lexical",
                    }
                },
            )
        return httpx.Response(200, json={"status": "ok"})

    patch_shared(
        monkeypatch,
        "_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(response), base_url="http://test"),
    )
    result = json.loads(await dispatch_query_typed(QueryHealthArgs()))
    assert result["rest_status_code"] == 200
    assert result["status"] == expected
    assert result["embedding"]["index_status"] == index
    assert result["embedding"]["search_mode"] == ("hybrid" if available else "lexical")


async def test_handover_review_is_advisory_and_scoped_to_active_sources(core):
    from rka.mcp.operation_args import QueryFreshnessArgs

    client, db = core
    await client.put("/api/status", json={"summary": "The current plan"})
    await db.execute(
        "UPDATE project_states SET updated_at='2026-08-03T12:00:00Z' WHERE project_id=?", [HERE]
    )
    for name, kind, project, pinned, status, ts in [
        ("oldpin", "note", HERE, 1, "active", "2026-08-01"),
        ("withdrawn", "log", HERE, 1, "retracted", "2026-08-08"),
        ("elsewhere", "log", OTHER, 0, "active", "2026-08-09"),
        ("plain", "note", HERE, 0, "active", "2026-08-10"),
        ("futurepin", "note", HERE, 1, "active", "2026-08-06"),
        ("oldrule", "directive", HERE, 1, "superseded", "2026-08-01"),
    ]:
        await db.execute(
            """INSERT INTO journal(id,type,source,content,project_id,pinned,status,created_at,updated_at)
               VALUES (?,?,'executor','private body',?,?,?,?,?)""",
            ["jrn_" + name, kind, project, pinned, status, ts, ts],
        )
    await db.commit()
    assert (await client.get("/api/freshness/check")).json()["handover_review"] is None
    await db.execute(
        """INSERT INTO journal(id,type,source,content,project_id,created_at,updated_at)
           VALUES ('jrn_new','log','executor','New material',?,'2026-08-04','2026-08-04')""",
        [HERE],
    )
    await db.commit()
    result = (await client.get("/api/freshness/check")).json()
    assert result["total_items"] == 0
    info = result["handover_review"]
    assert info["earlier_pinned_ids"] == ["jrn_oldpin"]
    assert info["latest_activity_id"] == "jrn_new"
    assert info["status_updated_at"] == "2026-08-03T12:00:00Z"
    assert "handover_review" not in (await client.get("/api/maintenance/summary")).json()
    for args in [QueryFreshnessArgs(project_id=HERE), QueryStatusArgs(project_id=HERE)]:
        out = await dispatch_query_typed(args)
        assert "jrn_new" in out and "jrn_oldpin" in out and "project status" in out
        assert "private body" not in out and "jrn_elsewhere" not in out
        assert "Knowledge base is fresh" not in out
    await client.put("/api/status", json={"summary": "Revisited"})
    await client.put("/api/notes/jrn_oldpin", json={"content": "Reviewed."})
    assert (await client.get("/api/freshness/check")).json()["handover_review"] is None


async def test_journal_replacement_marks_claim_stale_but_explicit_history_remains(core):
    client, db = core
    old = (await client.post("/api/notes", json={"content": "Old measurement."})).json()
    claim = (
        await client.post(
            "/api/claims",
            json={"source_entry_id": old["id"], "claim_type": "evidence", "content": "Measure."},
        )
    ).json()
    assert "id" in claim
    newer = await client.post(
        "/api/notes", json={"content": "Remeasured.", "supersedes": old["id"]}
    )
    assert newer.status_code == 201
    row = await db.fetchone(
        "SELECT stale FROM claims WHERE id=? AND project_id=?", [claim["id"], HERE]
    )
    assert row["stale"] == 1
    info = (await client.post("/api/context", json={"anchor_aware_ids": [old["id"]]})).json()
    assert old["id"] in info["sources"]
    assert any(old["id"] in e and "HISTORICAL" in e for e in info["entries"])


async def test_coverage_is_project_scoped_and_distinct_from_index_integrity(core):
    from tests.test_services.test_durable_embedding_backfill import setup_index

    client, db = core
    await setup_index(db, count=2)
    await client.post("/api/notes", json={"content": "Only one in this project."})
    covering = (
        await client.get("/api/maintenance/summary", params={"include_handover": True})
    ).json()["embedding_index"]
    assert covering["source_rows"] == 1 and covering["matching_metadata_rows"] == 0
    assert covering["coverage_basis"] == "metadata_only"
    assert "0/1" in await dispatch_query_typed(QueryStatusArgs(project_id=HERE))


@pytest.mark.parametrize("fault", ["malformed", "offline", "not_found"])
async def test_mcp_health_reports_unknown_retrieval_instead_of_claiming_ready(fault, monkeypatch):
    def response(request):
        if request.url.path == "/api/health":
            return httpx.Response(200, json={"status": "ok"})
        if fault == "offline":
            raise httpx.ReadTimeout("capabilities", request=request)
        if fault == "not_found":
            return httpx.Response(404)
        return httpx.Response(200, json={"embedding": {"available": "unexpected"}})

    patch_shared(
        monkeypatch,
        "_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(response), base_url="http://test"),
    )
    out = json.loads(await dispatch_query_typed(QueryHealthArgs()))
    assert (
        out["status"] == "degraded" and out["rest_status_code"] == 200 and out["embedding"] is None
    )
