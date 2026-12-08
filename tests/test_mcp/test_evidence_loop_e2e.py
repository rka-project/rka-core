"""Issue #217: the preview evidence families work end to end as documented.

Every write below is the operation's own published example with real IDs
substituted, sent through the typed ``rka_execute`` / ``rka_query`` tools into
a real in-process REST application. Nothing is mocked between the MCP tool and
the database, so field friction between the schema, the examples and the
services shows up here.
"""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest_asyncio
from mcp import types

import rka.mcp.server as server
from rka.api.app import create_app
from rka.config import RKAConfig
from rka.mcp.operations_schema import OPERATIONS_SCHEMA, operation_maturity
from tests.test_mcp.shared_patch import patch_shared


@pytest_asyncio.fixture
async def backend(tmp_path: Path, monkeypatch):
    app = create_app(
        RKAConfig(
            project_dir=tmp_path,
            db_path=Path("evidence-loop.db"),
            llm_enabled=False,
            embeddings_enabled=False,
        )
    )
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)

        def client(project_id: str | None = None) -> httpx.AsyncClient:
            headers = {"X-RKA-Actor": "executor"}
            if project_id:
                headers["X-RKA-Project"] = project_id
            return httpx.AsyncClient(transport=transport, base_url="http://core", headers=headers)

        patch_shared(monkeypatch, "_client", client)
        patch_shared(monkeypatch, "_record_entity", lambda *args, **kwargs: None)
        async with client() as unscoped:
            project = await unscoped.post("/api/projects", json={"name": "Evidence loop"})
            assert project.status_code == 200, project.text
        yield {"project_id": project.json()["id"], "client": client}


# The journal example locates characters 40-78. The service checks only that
# the span is inside the source, so the note just has to be long enough.
NOTE = "Latency notes from the frozen workload. The run measured 42 ms on the reference host."
OMIT = object()  # drop a field that the published example carries
EXECUTED: set[str] = set()  # operations that returned successfully, recorded at run time


async def call(tool: str, **args):
    request = types.CallToolRequest(
        params=types.CallToolRequestParams(name=tool, arguments={"args": args})
    )
    result = (await server.mcp._mcp_server.request_handlers[types.CallToolRequest](request)).root
    text = "\n".join(b.text for b in result.content if isinstance(b, types.TextContent))
    return result.isError, text


def example(operation: str, project_id: str, which: int = 0, **overrides) -> dict:
    """Published example number ``which`` for ``operation``, real values substituted."""
    call_args = dict(OPERATIONS_SCHEMA[operation]["examples"][which]["call"])
    assert call_args.pop("operation") == operation
    call_args["project_id"] = project_id
    call_args.update(overrides)
    return {key: value for key, value in call_args.items() if value is not OMIT}


async def execute(operation: str, project_id: str, which: int = 0, **overrides) -> dict:
    is_error, text = await call(
        "rka_execute", operation=operation, **example(operation, project_id, which, **overrides)
    )
    assert not is_error, f"{operation}: {text}"
    EXECUTED.add(operation)
    return json.loads(text)


async def query(operation: str, project_id: str, **args):
    is_error, text = await call("rka_query", operation=operation, project_id=project_id, **args)
    assert not is_error, f"{operation}: {text}"
    EXECUTED.add(operation)
    return json.loads(text)


PREVIEW_CORE_EXAMPLES = sorted(
    name
    for name, entry in OPERATIONS_SCHEMA.items()
    if operation_maturity(name) == "preview" and entry["category"] in {"experiments", "claims"}
)


async def test_experiment_to_claim_scope_loop_runs_on_the_published_examples(backend):
    pid = backend["project_id"]
    EXECUTED.clear()

    # Plan: an experiment, then a second immutable plan version.
    experiment = await execute("create_experiment", pid)
    exp_id = experiment["id"]
    assert exp_id.startswith("exp_") and experiment["status"] == "planned"
    replanned = await execute(
        "append_experiment_plan", pid, id=exp_id, expected_revision=experiment["revision"]
    )
    active = await execute(
        "transition_experiment", pid, id=exp_id, expected_revision=replanned["revision"]
    )
    assert active["status"] == "active"

    # Run: pinned to plan version 1, although version 2 now exists.
    run = await execute("create_experiment_run", pid, experiment_id=exp_id)
    run_id = run["id"]
    assert run["plan_version"] == 1 and run["status"] == "queued"
    started = await execute(
        "transition_experiment_run", pid, id=run_id, expected_revision=run["revision"]
    )
    assert started["status"] == "running"

    # Observe: an inconclusive result is recorded as such, with its locator.
    observation = await execute("record_experiment_observation", pid, run_id=run_id)
    obs_id = observation["id"]
    assert observation["direction"] == "inconclusive"
    locator = await execute("add_evidence_locator", pid, observation_id=obs_id)
    assert locator["locator_kind"] == "json_pointer"

    # Interpret a source note: staged, reviewed, then promoted to a claim.
    async with backend["client"](pid) as rest:
        note = await rest.post("/api/notes", json={"content": NOTE})
        assert note.status_code == 201, note.text
    staged = await execute("create_interpretation_candidate", pid, source_id=note.json()["id"])
    assert staged["review_status"] == "pending"
    reviewing = await execute(
        "triage_interpretation_candidate",
        pid,
        id=staged["id"],
        action="start_review",
        expected_revision=staged["revision"],
        grounding_verified=OMIT,
    )
    promoted = await execute(
        "triage_interpretation_candidate",
        pid,
        id=staged["id"],
        expected_revision=reviewing["revision"],
    )
    assert promoted["disposition"] == "promoted"
    claim_id = promoted["active_claim_id"]
    assert claim_id.startswith("clm_")

    # Interpret the observation: it cannot become a claim by itself. It is
    # attached to the reviewed claim with an explicit, non-supporting role.
    from_observation = await execute(
        "create_interpretation_candidate", pid, which=1, source_id=obs_id
    )
    hinted = await execute(
        "add_interpretation_hint",
        pid,
        id=from_observation["id"],
        related_candidate_id=staged["id"],
        kind="conflict",
        rationale="The note reports a point value; the run reports no difference.",
        expected_revision=from_observation["revision"],
    )
    assert any(hint["kind"] == "conflict" for hint in hinted["hints"]), sorted(hinted)
    current = await query("interpretation_candidates", pid, id=from_observation["id"])
    under_review = await execute(
        "triage_interpretation_candidate",
        pid,
        id=from_observation["id"],
        action="start_review",
        expected_revision=current["revision"],
        grounding_verified=OMIT,
    )
    attached = await execute(
        "triage_interpretation_candidate",
        pid,
        which=1,
        id=from_observation["id"],
        expected_revision=under_review["revision"],
        target_entity_id=claim_id,
    )
    assert attached["disposition"] == "classified_evidence"
    assert attached["disposition_target_id"] == claim_id

    # Bound: the claim gets a reviewed scope contract.
    before = await query("claim_scope", pid, id=claim_id)
    # Promotion already wrote revision 1, an incomplete draft, which is what
    # the second published example is for. The first one (revision 0) is for a
    # claim that has no scope at all.
    assert before["scope_readiness"] == "incomplete" and before["current_revision"] == 1
    scope = await execute("set_claim_scope", pid, which=1, claim_id=claim_id)
    assert scope["scope_readiness"] == "ready"
    assert scope["current"]["review_status"] == "reviewed"
    # Readiness of the scope never asserts scientific support.
    assert [finding["code"] for finding in scope["findings"]] == ["CLAIM_EVIDENCE_UNASSESSED"]

    # Read back through the typed queries.
    assert (await query("experiments", pid, id=exp_id))["id"] == exp_id
    runs = await query("experiment_runs", pid, filters={"experiment_id": exp_id})
    assert [item["id"] for item in runs] == [run_id]
    observations = await query("experiment_observations", pid, filters={"run_id": run_id})
    assert [item["id"] for item in observations] == [obs_id]
    read_scope = await query("claim_scope", pid, id=claim_id)
    assert read_scope["scope_readiness"] == "ready"
    resolved = await query("interpretation_candidates", pid, filters={"review_status": "resolved"})
    assert {item["id"] for item in resolved} == {staged["id"], from_observation["id"]}
    linked = await query("experiment_observations", pid, filters={"claim_id": claim_id})
    assert [item["id"] for item in linked] == [obs_id]

    # Check: a second party audits the run; reads then carry that state.
    audited = await execute("record_execution_audit", pid, target_id=run_id)
    assert audited["verdict"] == "verified_with_caveats"
    history = await query(
        "execution_audits", pid, filters={"target_type": "experiment_run", "target_id": run_id}
    )
    assert [item["id"] for item in history] == [audited["id"]]
    assert (await query("experiment_runs", pid, id=run_id))["audit"]["status"] == (
        "verified_with_caveats"
    )

    # Read: one call returns the claim with its scope, evidence and audit state.
    checked = await query("claim_verification_pack", pid, claim_ids=[claim_id])
    [entry] = checked["claims"]
    assert entry["scope"]["readiness"] == "ready"
    assert entry["evidence"][0]["run"]["audit"]["status"] == "verified_with_caveats"
    assert "run_not_audited" not in {warning["code"] for warning in entry["warnings"]}

    # Every preview evidence operation actually ran, and succeeded, in this loop.
    assert set(PREVIEW_CORE_EXAMPLES) - EXECUTED == set()


async def failing(operation: str, project_id: str, **overrides) -> str:
    is_error, text = await call(
        "rka_execute", operation=operation, **example(operation, project_id, **overrides)
    )
    assert is_error, f"{operation} unexpectedly succeeded: {text}"
    return text


async def queued_run(pid: str) -> tuple[str, dict]:
    experiment = await execute("create_experiment", pid)
    run = await execute("create_experiment_run", pid, experiment_id=experiment["id"])
    return experiment["id"], run


async def running_run(pid: str) -> dict:
    _, run = await queued_run(pid)
    return await execute(
        "transition_experiment_run", pid, id=run["id"], expected_revision=run["revision"]
    )


async def test_invalid_enum_is_rejected_before_the_backend(backend):
    pid = backend["project_id"]
    run = await running_run(pid)
    text = await failing(
        "record_experiment_observation", pid, run_id=run["id"], direction="confirmed"
    )
    # Rejected by the typed MCP schema, not by a backend round trip.
    assert "rka_executeArguments" in text and "API error" not in text
    assert "direction" in text and "inconclusive" in text
    assert await query("experiment_observations", pid, filters={"run_id": run["id"]}) == []
    # The same run does accept a valid observation, so the empty list above is meaningful.
    await execute("record_experiment_observation", pid, run_id=run["id"])


async def test_stale_revision_is_a_conflict_not_a_silent_overwrite(backend):
    pid = backend["project_id"]
    experiment = await execute("create_experiment", pid)
    await execute(
        "append_experiment_plan",
        pid,
        id=experiment["id"],
        expected_revision=experiment["revision"],
    )
    text = await failing(
        "append_experiment_plan",
        pid,
        id=experiment["id"],
        expected_revision=experiment["revision"],
    )
    assert "409" in text


async def test_run_cannot_skip_its_lifecycle(backend):
    pid = backend["project_id"]
    _, run = await queued_run(pid)
    text = await failing(
        "transition_experiment_run",
        pid,
        id=run["id"],
        expected_revision=run["revision"],
        action="succeed",
    )
    assert "API error 409" in text and "queued" in text
    # Nor can a result be recorded on a run that was never started.
    assert "API error 409" in await failing("record_experiment_observation", pid, run_id=run["id"])
    assert (await query("experiment_runs", pid, id=run["id"]))["status"] == "queued"


async def test_records_from_another_project_are_not_reachable(backend):
    pid = backend["project_id"]
    run = await running_run(pid)
    async with backend["client"]() as unscoped:
        other = (await unscoped.post("/api/projects", json={"name": "Other"})).json()["id"]
    # In its own project this write succeeds; from another one the run does not exist.
    assert "API error 404" in await failing(
        "record_experiment_observation", other, run_id=run["id"]
    )
    is_error, text = await call(
        "rka_query", operation="experiment_runs", project_id=other, id=run["id"]
    )
    assert is_error and "API error 404" in text
    await execute("record_experiment_observation", pid, run_id=run["id"])


async def test_observation_candidate_cannot_be_promoted_to_a_claim(backend):
    """An observation is evidence for a claim, never a claim by itself."""
    pid = backend["project_id"]
    run = await running_run(pid)
    observation = await execute("record_experiment_observation", pid, run_id=run["id"])
    candidate = await execute(
        "create_interpretation_candidate", pid, which=1, source_id=observation["id"]
    )
    reviewing = await execute(
        "triage_interpretation_candidate",
        pid,
        id=candidate["id"],
        action="start_review",
        expected_revision=candidate["revision"],
        grounding_verified=OMIT,
    )
    text = await failing(
        "triage_interpretation_candidate",
        pid,
        id=candidate["id"],
        expected_revision=reviewing["revision"],
    )
    assert "journal-backed" in text
    still = await query("interpretation_candidates", pid, id=candidate["id"])
    assert still["review_status"] == "in_review" and still["active_claim_id"] is None


async def test_observation_without_a_value_is_rejected_for_a_metric(backend):
    pid = backend["project_id"]
    run = await running_run(pid)
    text = await failing(
        "record_experiment_observation", pid, run_id=run["id"], kind="metric", value_text=OMIT
    )
    assert "metric requires value_real or value_text" in text
