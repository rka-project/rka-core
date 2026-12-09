"""Issue #218: missing vectors are counted per project and noticed without a restart."""

from __future__ import annotations

import pytest

from rka.services.embedding_index import finish_embedding_transition, get_embedding_index_state
from rka.services.embedding_jobs import EmbeddingJobs
from rka.services.maintenance import MaintenanceService
from rka.services.worker import EnrichmentWorker
from tests.test_services.test_durable_embedding_backfill import setup_index


def worker_for(db, service, **kwargs) -> EnrichmentWorker:
    return EnrichmentWorker(db=db, embeddings=service, poll_interval=0.01, **kwargs)


async def coverage(db, project_id="proj_default") -> dict:
    report = await MaintenanceService(db, project_id=project_id).get_pending_maintenance()
    return report["embedding_index"]


async def drain(worker: EnrichmentWorker) -> None:
    while await worker.run_once():
        pass


@pytest.mark.asyncio
async def test_report_counts_missing_vectors_for_this_project_only(db):
    await setup_index(db, count=3)
    await db.execute("INSERT INTO projects (id, name) VALUES ('prj_other', 'Other')")
    await db.execute(
        "INSERT INTO journal (id, project_id, content, type, source) "
        "VALUES ('jrn_other', 'prj_other', 'Other project note', 'note', 'executor')"
    )
    await db.commit()

    mine = await coverage(db)
    assert mine["scope"] == "project"
    assert mine["records_without_current_vector"]["journal"] == 3
    assert mine["missing_total"] == 3
    assert (await coverage(db, "prj_other"))["missing_total"] == 1


@pytest.mark.asyncio
async def test_missing_vectors_are_not_curation_items(db):
    await setup_index(db, count=2)
    report = await MaintenanceService(db, project_id="proj_default").get_pending_maintenance()
    assert report["embedding_index"]["missing_total"] == 2
    assert "embedding_index" not in report["categories"]
    assert report["total_items"] == sum(c["count"] for c in report["categories"].values())


@pytest.mark.asyncio
async def test_report_without_an_index_generation_makes_no_claim(db):
    report = await coverage(db)
    assert report["status"] == "unavailable"
    assert report["records_without_current_vector"] is None


@pytest.mark.asyncio
async def test_idle_worker_queues_the_existing_backfill_and_closes_the_gap(db):
    service, calls = await setup_index(db, count=3)
    worker = worker_for(db, service, coverage_check_interval=0.0)

    job = await worker.reconcile_vector_coverage()
    assert job is not None and job["job_type"] == "embedding_backfill"
    assert calls == [], "queuing the intent must not run inference"
    again = await worker.reconcile_vector_coverage()
    assert again["id"] == job["id"], "an active backfill is reused, not duplicated"

    await drain(worker)
    assert len(calls) == 3
    after = await coverage(db)
    assert after["missing_total"] == 0 and after["status"] == "ready" and after["hint"] is None
    assert await worker.reconcile_vector_coverage() is None, "a complete index queues nothing"


@pytest.mark.asyncio
async def test_unembeddable_record_does_not_requeue_a_backfill_forever(db):
    """A blank record never gets a vector; the check must not chase it."""
    service, calls = await setup_index(db, count=2)
    await db.execute(
        "INSERT INTO journal (id, project_id, content, type, source) "
        "VALUES ('jrn_blank', 'proj_default', '   ', 'note', 'executor')"
    )
    await db.commit()
    worker = worker_for(db, service, coverage_check_interval=0.0)

    for _ in range(5):
        await worker.reconcile_vector_coverage()
        await drain(worker)

    jobs = await db.fetchall("SELECT status FROM jobs WHERE job_type LIKE 'embedding_backfill%'")
    assert [row["status"] for row in jobs] == ["completed"], (
        "exactly one backfill, not one per check"
    )
    assert len(calls) == 2
    assert (await get_embedding_index_state(db)).status == "ready"
    report = await coverage(db)
    assert report["missing_total"] == 1
    assert "no embeddable text" in report["hint"]

    # A genuinely new record above that residual is still picked up.
    await db.execute(
        "INSERT INTO journal (id, project_id, content, type, source) "
        "VALUES ('jrn_new', 'proj_default', 'A new synthetic note', 'note', 'executor')"
    )
    await db.commit()
    assert await worker.reconcile_vector_coverage() is not None
    await drain(worker)
    assert len(calls) == 3
    assert await worker.reconcile_vector_coverage() is None


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["failed", "partial"])
async def test_check_never_touches_a_generation_that_is_not_ready(db, status):
    """The guard reads the index status, not the history of job rows."""
    service, calls = await setup_index(db, count=2)
    await db.execute(
        "UPDATE embedding_index_state SET status = ?, last_error = 'synthetic failure'", [status]
    )
    await db.commit()
    before = dict(await db.fetchone("SELECT * FROM embedding_index_state"))
    worker = worker_for(db, service, coverage_check_interval=0.0)

    assert await worker.reconcile_vector_coverage() is None
    assert await db.fetchone("SELECT id FROM jobs") is None
    assert dict(await db.fetchone("SELECT * FROM embedding_index_state")) == before
    assert calls == []


@pytest.mark.asyncio
async def test_first_check_is_deferred_by_the_interval(db):
    service, calls = await setup_index(db, count=1)
    worker = worker_for(db, service, coverage_check_interval=3600.0)
    await worker._maybe_reconcile_vector_coverage()
    assert await db.fetchone("SELECT id FROM jobs") is None
    worker._next_coverage_check = 0.0
    await worker._maybe_reconcile_vector_coverage()
    assert await db.fetchone("SELECT id FROM jobs") is not None
    assert calls == []


@pytest.mark.asyncio
async def test_run_forever_reconciles_when_idle(db):
    import asyncio

    service, calls = await setup_index(db, count=2)
    worker = worker_for(db, service, coverage_check_interval=0.0)
    stop = asyncio.Event()
    task = asyncio.create_task(worker.run_forever(stop))
    for _ in range(1500):
        await asyncio.sleep(0.02)
        if (await coverage(db))["missing_total"] == 0:
            break
    stop.set()
    await task
    assert len(calls) == 2
    assert (await coverage(db))["missing_total"] == 0


@pytest.mark.asyncio
async def test_coverage_check_can_be_disabled(db):
    service, calls = await setup_index(db, count=1)
    worker = worker_for(db, service, coverage_check_interval=None)
    await worker._maybe_reconcile_vector_coverage()
    assert await db.fetchone("SELECT id FROM jobs") is None
    assert calls == []


@pytest.mark.asyncio
async def test_failed_backfill_is_reported_and_never_retried_unattended(db):
    service, calls = await setup_index(db, count=2)
    job = await EmbeddingJobs(db).request(service)
    await db.execute(
        "UPDATE jobs SET status='failed', last_error='synthetic failure' WHERE id=?", [job["id"]]
    )
    await db.commit()
    state = await get_embedding_index_state(db)
    await finish_embedding_transition(
        db, generation=state.generation, success=False, error="synthetic failure"
    )

    worker = worker_for(db, service, coverage_check_interval=0.0)
    await worker.reconcile_vector_coverage()
    await drain(worker)
    assert calls == [], "a failed generation must not be re-inferred automatically"
    queued = await db.fetchall("SELECT status FROM jobs WHERE job_type LIKE 'embedding_backfill%'")
    assert [row["status"] for row in queued] == ["failed"]

    report = await coverage(db)
    assert report["status"] in {"failed", "partial"}
    assert report["has_backfill_error"] is True
    assert report["missing_total"] == 2
    assert "not retried automatically" in report["hint"]
    assert "synthetic failure" not in str(report), "the stored error text is not echoed"


@pytest.mark.asyncio
async def test_a_failing_check_does_not_stop_the_worker(db, monkeypatch):
    service, _ = await setup_index(db, count=1)
    worker = worker_for(db, service, coverage_check_interval=0.0)

    async def boom(self, *args, **kwargs):
        raise RuntimeError("synthetic check failure")

    monkeypatch.setattr(EmbeddingJobs, "request", boom)
    assert await worker.reconcile_vector_coverage() is None
