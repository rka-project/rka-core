"""Issue #221: one read across projects, and hook events on the change ledger."""

from __future__ import annotations

import json

from tests.test_mcp.test_evidence_loop_e2e import backend, call, execute, query  # noqa: F401
from tests.test_mcp.test_mission_provenance_e2e import (
    create_mission,
    mission_id,
    report_args,
    seed,
)


async def overview(**args) -> list[dict]:
    is_error, text = await call("rka_query", operation="portfolio_overview", **args)
    assert not is_error, text
    return json.loads(text)


def by_id(items: list[dict]) -> dict[str, dict]:
    return {item["project_id"]: item for item in items}


async def test_overview_needs_no_project_and_counts_each_project_separately(backend):
    ids = await seed(backend)  # one experiment, run, observation
    _, text = await create_mission(ids)
    reported = mission_id(text)
    assert not (await call("rka_execute", **report_args(ids, reported)))[0]
    await create_mission(ids)  # a second mission, left pending
    async with backend["client"]() as unscoped:
        quiet = (await unscoped.post("/api/projects", json={"name": "Quiet"})).json()["id"]

    projects = by_id(await overview())
    busy = projects[ids["pid"]]
    assert busy["name"] == "Evidence loop"
    assert busy["pending_missions_count"] == 1 and busy["active_missions_count"] == 0
    assert busy["unverified_reports_count"] == 1
    assert busy["last_activity_at"] is not None
    assert projects[quiet] == {
        "project_id": quiet,
        "name": "Quiet",
        "phase": "literature",
        "last_activity_at": None,
        "open_checkpoints_count": 0,
        "pending_missions_count": 0,
        "active_missions_count": 0,
        "blocked_missions_count": 0,
        "pending_review_count": 0,
        "pending_interpretations_count": 0,
        "stale_claims_count": 0,
        "unverified_reports_count": 0,
    }

    # A passing audit clears the unverified count; a disputed one brings it back.
    await execute(
        "record_execution_audit",
        ids["pid"],
        target_type="mission",
        target_id=reported,
        verdict="verified",
        checks=[],
    )
    assert by_id(await overview())[ids["pid"]]["unverified_reports_count"] == 0
    await execute(
        "record_execution_audit",
        ids["pid"],
        target_type="mission",
        target_id=reported,
        verdict="disputed",
        checks=[],
    )
    assert by_id(await overview())[ids["pid"]]["unverified_reports_count"] == 1


async def test_active_only_drops_projects_with_nothing_open_and_no_recent_activity(backend):
    ids = await seed(backend)
    await create_mission(ids)
    async with backend["client"]() as unscoped:
        quiet = (await unscoped.post("/api/projects", json={"name": "Quiet"})).json()["id"]
    listed = by_id(await overview(active_only=True))
    assert ids["pid"] in listed and quiet not in listed
    assert quiet in by_id(await overview())


async def test_pending_interpretations_and_open_checkpoints_are_counted(backend):
    ids = await seed(backend)
    await execute(
        "create_interpretation_candidate", ids["pid"], which=1, source_id=ids["observation"]
    )
    _, text = await create_mission(ids)
    is_error, text = await call(
        "rka_execute",
        operation="submit_checkpoint",
        project_id=ids["pid"],
        mission_id=mission_id(text),
        type="clarification",
        description="Which baseline?",
    )
    assert not is_error, text
    project = by_id(await overview())[ids["pid"]]
    assert project["pending_interpretations_count"] == 1
    assert project["open_checkpoints_count"] == 1


async def test_overview_exposes_counts_only(backend):
    ids = await seed(backend)
    await create_mission(ids)
    text = json.dumps(await overview())
    assert "Measure latency" not in text and "mis_" not in text


async def test_hook_event_is_read_from_changes_since_on_the_same_cursor(backend):
    pid = backend["project_id"]
    before = await query("changes_since", pid, cursor=0, limit=500)
    is_error, text = await call(
        "rka_execute",
        operation="hook_add",
        project_id=pid,
        event="periodic",
        handler_type="brain_notify",
        name="weekly check",
        handler_config={"severity": "warning", "content_template": {"note": "review {topic}"}},
    )
    assert not is_error, text
    hook_id = json.loads(text)["id"]
    async with backend["client"](pid) as rest:
        fired = await rest.post(
            "/api/hooks/fire", json={"event": "periodic", "payload": {"topic": "baselines"}}
        )
        assert fired.status_code == 200, fired.text

    after = await query("changes_since", pid, cursor=before["next_cursor"], limit=500)
    events = [c for c in after["changes"] if c["entity_type"] == "hook_trigger"]
    assert len(events) == 1
    assert events[0]["entity_id"] == hook_id and events[0]["operation"] == "insert"
    assert events[0]["details"] == {
        "event_type": "hook_triggered",
        "hook_id": hook_id,
        "hook_name": "weekly check",
        "event": "periodic",
        "severity": "warning",
        "content": {"note": "review baselines"},
    }
    # Reading again from the delivered cursor returns nothing new: it is a ledger, not a queue.
    again = await query("changes_since", pid, cursor=after["next_cursor"], limit=500)
    assert [c for c in again["changes"] if c["entity_type"] == "hook_trigger"] == []

    # Another project never sees it.
    async with backend["client"]() as unscoped:
        other = (await unscoped.post("/api/projects", json={"name": "Other"})).json()["id"]
    elsewhere = await query("changes_since", other, cursor=0, limit=500)
    assert [c for c in elsewhere["changes"] if c["entity_type"] == "hook_trigger"] == []
