"""Issue #253: a bootstrap run through MCP is recorded, reviewable and not repeated."""

from __future__ import annotations

import asyncio
import json
import re

import pytest

from rka.mcp import verb_dispatch
from rka.mcp.operation_args import BootstrapWorkspaceArgs, QueryBootstrapReviewArgs
from tests.test_api.test_file_access_boundary import file_boundary, server  # noqa: F401

PID = "proj_default"


@pytest.fixture
def host_inbox(file_boundary, monkeypatch):  # noqa: F811
    client, inbox, _ = file_boundary
    monkeypatch.setenv("RKA_HOST_FILE_ROOTS", json.dumps([str(inbox)]))
    (inbox / "method.md").write_text("# Method\n\nWe froze the workload before measuring.\n")
    return client, inbox


async def bootstrap(inbox, **extra) -> str:
    return await verb_dispatch.dispatch_execute_typed(
        BootstrapWorkspaceArgs(project_id=PID, folder_path=str(inbox), **extra)
    )


def scan_id(text: str) -> str:
    return re.search(r"scn_[0-9A-Z]+", text).group(0)


def counts(text: str) -> dict[str, int]:
    return {
        key.lower(): int(value)
        for key, value in re.findall(r"(Processed|Created|Skipped|Errors): (\d+)", text)
    }


async def log_rows(db) -> list[dict]:
    return [
        dict(row)
        for row in await db.fetchall(
            "SELECT scan_id, file_path, category, entity_type, entity_id FROM bootstrap_log ORDER BY id"
        )
    ]


async def test_bootstrap_is_logged_and_review_lists_what_it_created(host_inbox, db):
    _, inbox = host_inbox
    text = await bootstrap(inbox)
    created = counts(text)["created"]
    assert created >= 2 and counts(text)["errors"] == 0

    rows = await log_rows(db)
    assert len(rows) == created
    assert {row["scan_id"] for row in rows} == {scan_id(text)}
    assert {row["file_path"] for row in rows} == {"allowed.txt", "method.md"}
    assert all(row["entity_type"] == "journal" and row["category"] for row in rows)
    # Every logged id is a real journal entry in the project.
    for row in rows:
        entry = await db.fetchone("SELECT project_id FROM journal WHERE id = ?", [row["entity_id"]])
        assert entry is not None and entry["project_id"] == PID

    review = await verb_dispatch.dispatch_query_typed(
        QueryBootstrapReviewArgs(project_id=PID, id=scan_id(text))
    )
    assert f"Total entries created: {created}" in review
    assert "No entries found" not in review


async def test_second_bootstrap_of_an_unchanged_folder_creates_nothing(host_inbox, db):
    _, inbox = host_inbox
    first = await bootstrap(inbox)
    entries = (await db.fetchone("SELECT count(*) AS n FROM journal"))["n"]
    second = await bootstrap(inbox)
    assert counts(second)["created"] == 0
    assert counts(second)["skipped"] == 2
    assert (await db.fetchone("SELECT count(*) AS n FROM journal"))["n"] == entries
    assert len(await log_rows(db)) == counts(first)["created"]

    # A changed file is new content and is ingested; the unchanged one is not.
    (inbox / "method.md").write_text("# Method\n\nWe now randomise the order too.\n")
    third = await bootstrap(inbox)
    assert counts(third)["created"] >= 1 and counts(third)["skipped"] == 1


def ingest_body(**extra) -> dict:
    return {
        "scan_id": "scn_RETRY",
        "relative_path": "note.txt",
        "filename": "note.txt",
        "content": "A note sent twice by a client that timed out.",
        "content_type": "text",
        "proposed_type": "note",
        **extra,
    }


async def test_a_repeated_ingest_request_does_not_create_a_second_entry(host_inbox, db):
    client, _ = host_inbox
    body = ingest_body(file_hash="a" * 64, category="note")
    async with client() as api:
        first = (await api.post("/api/workspace/ingest/with-content", json=body)).json()
        again = (await api.post("/api/workspace/ingest/with-content", json=body)).json()
    assert first["success"] and first["entity_count"] == 1 and "duplicate" not in first
    assert again["success"] and again["duplicate"] is True and again["entity_count"] == 0
    assert again["entity_ids"] == first["entity_ids"]
    assert (await db.fetchone("SELECT count(*) AS n FROM journal"))["n"] == 1


async def test_same_content_in_another_project_is_not_a_duplicate(host_inbox, db):
    client, _ = host_inbox
    body = ingest_body(file_hash="b" * 64, category="note")
    async with client() as api:
        other = (await api.post("/api/projects", json={"name": "Other"})).json()["id"]
        first = (await api.post("/api/workspace/ingest/with-content", json=body)).json()
        elsewhere = (
            await api.post(
                "/api/workspace/ingest/with-content", json=body, headers={"X-RKA-Project": other}
            )
        ).json()
    assert first["entity_count"] == 1
    assert elsewhere["entity_count"] == 1 and "duplicate" not in elsewhere


async def test_a_client_that_sends_no_file_hash_is_served_without_a_log(host_inbox, db):
    client, _ = host_inbox
    async with client() as api:
        response = await api.post("/api/workspace/ingest/with-content", json=ingest_body())
    assert response.status_code == 200 and response.json()["success"] is True
    assert await log_rows(db) == []


async def test_dry_run_records_nothing(host_inbox, db):
    _, inbox = host_inbox
    text = await bootstrap(inbox, dry_run=True)
    assert "DRY RUN" in text
    assert await log_rows(db) == []
    assert (await db.fetchone("SELECT count(*) AS n FROM journal"))["n"] == 0


async def test_identical_content_in_two_files_is_ingested_once(host_inbox, db):
    _, inbox = host_inbox
    (inbox / "copy.md").write_text((inbox / "method.md").read_text())
    text = await bootstrap(inbox)
    # The scan cannot know yet; the route detects the second copy.
    assert "already ingested, skipped" in text
    assert counts(text)["skipped"] == 1 and counts(text)["errors"] == 0
    paths = [row["file_path"] for row in await log_rows(db)]
    assert len({"method.md", "copy.md"} & set(paths)) == 1


async def test_overlapping_requests_for_one_file_create_one_entry(host_inbox, db):
    client, _ = host_inbox
    body = ingest_body(file_hash="c" * 64, category="note")
    async with client() as api:
        replies = await asyncio.gather(
            *[api.post("/api/workspace/ingest/with-content", json=body) for _ in range(4)]
        )
    results = [reply.json() for reply in replies]
    assert sum(1 for item in results if not item.get("duplicate")) == 1
    assert len({tuple(item["entity_ids"]) for item in results}) == 1
    assert (await db.fetchone("SELECT count(*) AS n FROM journal"))["n"] == 1
    assert len(await log_rows(db)) == 1


async def test_bibtex_is_logged_as_literature(host_inbox, db):
    client, _ = host_inbox
    bibtex = "@article{doe2024latency, title={Latency under load}, author={Doe, J.}, year={2024}}"
    body = ingest_body(
        content=bibtex,
        content_type="bibtex",
        relative_path="refs.bib",
        filename="refs.bib",
        file_hash="d" * 64,
        category="bibliography",
    )
    async with client() as api:
        reply = (await api.post("/api/workspace/ingest/with-content", json=body)).json()
    assert reply["success"] and reply["entity_count"] == 1
    [row] = await log_rows(db)
    assert row["entity_type"] == "literature" and row["category"] == "bibliography"
    assert row["entity_id"] == reply["entity_ids"][0]


async def test_unsupported_content_type_is_rejected_even_for_a_logged_hash(host_inbox, db):
    client, _ = host_inbox
    body = ingest_body(file_hash="e" * 64, category="note")
    async with client() as api:
        await api.post("/api/workspace/ingest/with-content", json=body)
        reply = await api.post(
            "/api/workspace/ingest/with-content", json={**body, "content_type": "weird"}
        )
    assert reply.status_code == 400


async def test_rerun_that_creates_nothing_does_not_point_at_an_empty_review(host_inbox, db):
    _, inbox = host_inbox
    first = await bootstrap(inbox)
    # The review hint names the typed read (rka_review_bootstrap is not a tool).
    assert "operation='bootstrap_review'" in first
    assert "operation='bootstrap_review'" not in await bootstrap(inbox)
