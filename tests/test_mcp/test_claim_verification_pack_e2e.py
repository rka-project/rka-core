"""Issue #222: one read returns what is needed to check a claim against the record."""

from __future__ import annotations

from tests.test_mcp.test_evidence_loop_e2e import (  # noqa: F401
    NOTE,
    OMIT,
    backend,
    call,
    execute,
    query,
)
from tests.test_mcp.test_mission_provenance_e2e import (
    create_mission,
    mission_id,
    report_args,
    seed,
)


async def evidenced_claim(backend) -> dict:
    """A promoted claim with one reviewed (qualifier) observation and a locator."""
    ids = await seed(backend)
    pid = ids["pid"]
    ids["locator"] = (
        await execute("add_evidence_locator", pid, observation_id=ids["observation"])
    )["id"]
    async with backend["client"](pid) as rest:
        note = await rest.post("/api/notes", json={"content": NOTE})
        assert note.status_code == 201, note.text
    ids["note"] = note.json()["id"]
    staged = await execute("create_interpretation_candidate", pid, source_id=ids["note"])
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
    ids["claim"] = promoted["active_claim_id"]
    from_observation = await execute(
        "create_interpretation_candidate", pid, which=1, source_id=ids["observation"]
    )
    under_review = await execute(
        "triage_interpretation_candidate",
        pid,
        id=from_observation["id"],
        action="start_review",
        expected_revision=from_observation["revision"],
        grounding_verified=OMIT,
    )
    await execute(
        "triage_interpretation_candidate",
        pid,
        which=1,
        id=from_observation["id"],
        expected_revision=under_review["revision"],
        target_entity_id=ids["claim"],
    )
    return ids


async def pack(pid: str, **selectors) -> dict:
    return await query("claim_verification_pack", pid, **selectors)


def codes(entry: dict) -> set[str]:
    return {warning["code"] for warning in entry["warnings"]}


async def rest_post(backend, pid: str, path: str, body: dict, status: int = 201) -> dict:
    async with backend["client"](pid) as rest:
        response = await rest.post(path, json=body)
        assert response.status_code == status, response.text
    return response.json()


async def test_pack_carries_claim_scope_evidence_locator_and_run(backend):
    ids = await evidenced_claim(backend)
    result = await pack(ids["pid"], claim_ids=[ids["claim"]])

    assert result["claim_count"] == 1 and result["truncated"] is False
    assert result["not_found"] == {}
    entry = result["claims"][0]
    assert entry["claim"]["id"] == ids["claim"]
    assert entry["claim"]["evidence_status"] == "unassessed"
    assert entry["included_via"] == {"via": "claim_id"}
    # Promotion wrote a draft scope; the pack shows it and says it is not ready.
    assert entry["scope"]["readiness"] == "incomplete"
    assert entry["scope"]["contract"]["revision"] == 1
    assert {
        "conditions",
        "prohibited_extensions",
        "falsifier",
        "uncertainty",
        "extension_policy",
    } <= set(entry["scope"]["contract"])

    [evidence] = entry["evidence"]
    assert evidence["role"] == "qualifier"
    assert evidence["observation"]["id"] == ids["observation"]
    assert evidence["observation"]["direction"] == "inconclusive"
    assert "sample_size" in evidence["observation"]
    assert [locator["id"] for locator in evidence["locators"]] == [ids["locator"]]
    assert len(evidence["locators"][0]["content_hash"]) == 64
    assert evidence["run"]["id"] == ids["run"]
    assert evidence["run"]["audit"]["status"] == "unverified"
    assert entry["evidence_summary"] == {
        "by_role": {"qualifier": 1},
        "by_direction": {"inconclusive": 1},
    }

    assert {
        "claim_not_reviewed",
        "scope_not_ready",
        "run_not_audited",
        "run_not_succeeded",
    } <= codes(entry)
    assert "no_reviewed_evidence" not in codes(entry)
    assert "observation_without_locator" not in codes(entry)
    assert result["warning_counts"]["run_not_audited"] == 1


async def test_audit_warnings_follow_the_latest_audit_of_run_observation_and_mission(backend):
    ids = await evidenced_claim(backend)
    pid = ids["pid"]
    _, text = await create_mission(ids)
    mission = mission_id(text)
    is_error, text = await call("rka_execute", **report_args(ids, mission))
    assert not is_error, text

    entry = (await pack(pid, claim_ids=[ids["claim"]]))["claims"][0]
    [linked] = entry["evidence"][0]["missions"]
    assert linked["id"] == mission
    assert linked["audit"]["status"] == "unverified"
    assert {"run_not_audited", "mission_not_audited"} <= codes(entry)

    await execute("record_execution_audit", pid, target_id=ids["run"])
    await execute(
        "record_execution_audit",
        pid,
        target_type="mission",
        target_id=mission,
        verdict="verified",
        checks=OMIT,
    )
    entry = (await pack(pid, claim_ids=[ids["claim"]]))["claims"][0]
    assert entry["evidence"][0]["run"]["audit"]["status"] == "verified_with_caveats"
    assert not {"run_not_audited", "mission_not_audited"} & codes(entry)

    # A disputed audit of the observation is reported next to the passing run.
    disputed = await execute(
        "record_execution_audit",
        pid,
        target_type="experiment_observation",
        target_id=ids["observation"],
        verdict="disputed",
        checks=OMIT,
    )
    entry = (await pack(pid, claim_ids=[ids["claim"]]))["claims"][0]
    [warning] = [w for w in entry["warnings"] if w["code"] == "observation_audit_disputed"]
    assert warning["observation_id"] == ids["observation"]
    assert warning["audit_id"] == disputed["id"]


async def test_contradictions_clusters_and_research_question_selection(backend):
    ids = await evidenced_claim(backend)
    pid = ids["pid"]
    rival = await rest_post(
        backend,
        pid,
        "/api/claims",
        {
            "source_entry_id": ids["note"],
            "claim_type": "evidence",
            "content": "The frozen workload shows no latency difference.",
        },
    )
    edge = await rest_post(
        backend,
        pid,
        "/api/claims/edges",
        {
            "source_claim_id": rival["id"],
            "target_claim_id": ids["claim"],
            "relation": "contradicts",
            "confidence": 0.8,
        },
    )
    question = await rest_post(
        backend,
        pid,
        "/api/decisions",
        {
            "question": "Does the change reduce latency?",
            "phase": "test",
            "decided_by": "pi",
            "kind": "research_question",
        },
    )
    cluster = await rest_post(
        backend,
        pid,
        "/api/clusters",
        {
            "label": "latency",
            "research_question_id": question["id"],
        },
    )
    await rest_post(
        backend,
        pid,
        "/api/claims/edges",
        {
            "source_claim_id": ids["claim"],
            "cluster_id": cluster["id"],
            "relation": "member_of",
        },
    )

    by_question = await pack(pid, research_question_ids=[question["id"]])
    [entry] = by_question["claims"]
    assert entry["claim"]["id"] == ids["claim"]
    assert entry["included_via"] == {
        "via": "research_question",
        "research_question_id": question["id"],
        "cluster_id": cluster["id"],
    }
    assert entry["clusters"] == [
        {
            "id": cluster["id"],
            "label": "latency",
            "confidence": "emerging",
            "research_question_id": question["id"],
        }
    ]
    [contradiction] = entry["contradictions"]
    assert contradiction["edge_id"] == edge["id"]
    assert contradiction["claim_id"] == rival["id"]
    assert contradiction["content"] == rival["content"]
    assert contradiction["current"] is True
    assert "open_contradiction" in codes(entry)

    # An edge in each direction is still one rival.
    await rest_post(
        backend,
        pid,
        "/api/claims/edges",
        {
            "source_claim_id": ids["claim"],
            "target_claim_id": rival["id"],
            "relation": "contradicts",
        },
    )
    entry = (await pack(pid, claim_ids=[ids["claim"]]))["claims"][0]
    assert [item["claim_id"] for item in entry["contradictions"]] == [rival["id"]]

    # An open flag on the claim's cluster is shown; a resolved one is not.
    flag = await rest_post(
        backend,
        pid,
        "/api/review-queue",
        {
            "item_type": "cluster",
            "item_id": cluster["id"],
            "flag": "potential_contradiction",
        },
    )
    flagged = (await pack(pid, claim_ids=[ids["claim"]]))["claims"][0]
    assert [(item["id"], item["flag"]) for item in flagged["review_flags"]] == [
        (flag["id"], "potential_contradiction")
    ]
    async with backend["client"](pid) as rest:
        resolved = await rest.put(
            f"/api/review-queue/{flag['id']}",
            json={"status": "resolved", "resolution": "checked", "resolved_by": "pi"},
        )
        assert resolved.status_code == 200, resolved.text
    assert (await pack(pid, claim_ids=[ids["claim"]]))["claims"][0]["review_flags"] == []

    by_cluster = await pack(pid, cluster_ids=[cluster["id"]])
    assert [item["claim"]["id"] for item in by_cluster["claims"]] == [ids["claim"]]

    # The rival has no reviewed evidence, and sees the same edge from its side.
    both = await pack(pid, claim_ids=[rival["id"], ids["claim"]], limit=1)
    assert both["matched_count"] == 2 and both["truncated"] is True
    [rival_entry] = both["claims"]
    assert rival_entry["claim"]["id"] == rival["id"]
    assert rival_entry["evidence"] == []
    assert rival_entry["contradictions"][0]["claim_id"] == ids["claim"]
    assert {"no_reviewed_evidence", "open_contradiction"} <= codes(rival_entry)


async def test_search_selection_missing_ids_and_empty_selector(backend):
    ids = await evidenced_claim(backend)
    pid = ids["pid"]

    found = await pack(pid, angle_queries=["measured"])
    assert ids["claim"] in [item["claim"]["id"] for item in found["claims"]]
    via = next(i for i in found["claims"] if i["claim"]["id"] == ids["claim"])["included_via"]
    assert via["via"] == "search" and via["query"] == "measured"

    missing = await pack(pid, claim_ids=["clm_missing", ids["claim"]], cluster_ids=["ecl_missing"])
    assert missing["not_found"] == {"claim_ids": ["clm_missing"], "cluster_ids": ["ecl_missing"]}
    assert [item["claim"]["id"] for item in missing["claims"]] == [ids["claim"]]

    is_error, text = await call("rka_query", operation="claim_verification_pack", project_id=pid)
    assert is_error and "at least one of" in text


async def test_pack_is_project_scoped_and_read_only(backend):
    ids = await evidenced_claim(backend)
    async with backend["client"]() as unscoped:
        other = (await unscoped.post("/api/projects", json={"name": "Other"})).json()["id"]

    foreign = await pack(other, claim_ids=[ids["claim"]])
    assert foreign["claims"] == [] and foreign["not_found"] == {"claim_ids": [ids["claim"]]}

    before = await query("changes_since", ids["pid"])
    await pack(ids["pid"], claim_ids=[ids["claim"]])
    after = await query("changes_since", ids["pid"])
    assert after == before


async def resolve_stale(backend, pid: str, claim_id: str, verdict: str) -> None:
    async with backend["client"](pid) as rest:
        flagged = await rest.put(f"/api/claims/{claim_id}", json={"stale": True})
        assert flagged.status_code == 200, flagged.text
        resolved = await rest.post(
            "/api/freshness/resolve-stale",
            json={
                "entity_id": claim_id,
                "verdict": verdict,
                "resolution": "Withdrawn after rerun.",
                "resolved_by": "pi",
            },
        )
        assert resolved.status_code == 200, resolved.text


async def test_retracted_claim_is_reported_not_current_and_stops_being_an_open_rival(backend):
    ids = await evidenced_claim(backend)
    pid = ids["pid"]
    rival = await rest_post(
        backend,
        pid,
        "/api/claims",
        {
            "source_entry_id": ids["note"],
            "claim_type": "evidence",
            "content": "The frozen workload shows no latency difference.",
        },
    )
    await rest_post(
        backend,
        pid,
        "/api/claims/edges",
        {
            "source_claim_id": rival["id"],
            "target_claim_id": ids["claim"],
            "relation": "contradicts",
        },
    )
    await resolve_stale(backend, pid, rival["id"], "retracted")

    result = await pack(pid, claim_ids=[rival["id"], ids["claim"]])
    retracted, kept = result["claims"]
    # resolve_stale leaves staleness green; the verdict still makes it not current.
    assert retracted["claim"]["staleness_verdict"] == "retracted"
    [warning] = [w for w in retracted["warnings"] if w["code"] == "claim_not_current"]
    assert "staleness_verdict:retracted" in warning["reasons"]
    assert "claim_not_current" not in codes(kept)
    # The edge remains on record, but a retracted rival is not an open contradiction.
    assert [item["current"] for item in kept["contradictions"]] == [False]
    assert "open_contradiction" not in codes(kept)


async def test_mission_bound_to_the_experiment_without_a_report_is_not_listed(backend):
    ids = await evidenced_claim(backend)
    is_error, text = await create_mission(ids, linked_experiment_id=ids["experiment"])
    assert not is_error, text
    entry = (await pack(ids["pid"], claim_ids=[ids["claim"]]))["claims"][0]
    assert entry["evidence"][0]["missions"] == []
    assert "mission_not_audited" not in codes(entry)


async def test_self_audit_passes_with_a_warning(backend):
    ids = await evidenced_claim(backend)
    pid = ids["pid"]
    _, text = await create_mission(ids)
    mission = mission_id(text)
    is_error, text = await call("rka_execute", **report_args(ids, mission))
    assert not is_error, text
    # The report names codex as the executor; codex then audits its own run.
    await execute(
        "record_execution_audit",
        pid,
        target_id=ids["run"],
        auditor_tool="codex",
        verdict="verified",
        checks=OMIT,
    )
    entry = (await pack(pid, claim_ids=[ids["claim"]]))["claims"][0]
    assert entry["evidence"][0]["run"]["audit"]["independent"] is False
    assert "run_audit_not_independent" in codes(entry)
    assert "run_not_audited" not in codes(entry)
