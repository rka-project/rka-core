"""Issue #219: execution provenance on missions and reports, end to end.

Typed MCP tools into a real in-process REST application; nothing mocked between.
"""

from __future__ import annotations

import json

import pytest

from tests.test_mcp.test_evidence_loop_e2e import backend, call, execute, query  # noqa: F401

SHA_BASE = "0123456789abcdef0123456789abcdef01234567"
SHA_HEAD = "89abcdef0123456789abcdef0123456789abcdef"


async def seed(backend) -> dict:
    """A decision, an experiment, a running run and one observation."""
    pid = backend["project_id"]
    async with backend["client"](pid) as rest:
        decision = await rest.post(
            "/api/decisions",
            json={"question": "Is latency acceptable?", "phase": "test", "decided_by": "pi"},
        )
        assert decision.status_code == 201, decision.text
    experiment = await execute("create_experiment", pid)
    run = await execute("create_experiment_run", pid, experiment_id=experiment["id"])
    run = await execute(
        "transition_experiment_run", pid, id=run["id"], expected_revision=run["revision"]
    )
    observation = await execute("record_experiment_observation", pid, run_id=run["id"])
    return {
        "pid": pid,
        "decision": decision.json()["id"],
        "experiment": experiment["id"],
        "run": run["id"],
        "observation": observation["id"],
    }


async def create_mission(ids: dict, **extra) -> tuple[bool, str]:
    return await call(
        "rka_execute",
        operation="create_mission",
        project_id=ids["pid"],
        phase="test",
        objective="Measure latency under the frozen workload.",
        motivated_by_decision=ids["decision"],
        **extra,
    )


def mission_id(text: str) -> str:
    return next(token for token in text.replace(":", " ").split() if token.startswith("mis_"))


async def links(backend, source_id: str) -> set[tuple[str, str, str]]:
    async with backend["client"](backend["project_id"]) as rest:
        response = await rest.get(f"/api/graph/ego/{source_id}", params={"depth": 1})
        assert response.status_code == 200, response.text
    return {
        (edge["source"], edge.get("type") or edge.get("link_type"), edge["target"])
        for edge in response.json()["edges"]
    }


PROVENANCE = {
    "executor_target": "codex",
    "executor_model": "synthetic-model",
    "workspace_ref": "https://example.test/lab/project",
    "base_commit_sha": SHA_BASE,
    "session_ref": {"tool": "codex", "session_id": "thread-123"},
}


async def test_mission_records_who_runs_it_and_which_experiment(backend):
    ids = await seed(backend)
    is_error, text = await create_mission(ids, **PROVENANCE, linked_experiment_id=ids["experiment"])
    assert not is_error, text
    mis = mission_id(text)

    read = await query("mission", ids["pid"], id=mis)
    for field, value in PROVENANCE.items():
        assert read[field] == value
    assert read["linked_experiment_id"] == ids["experiment"]
    assert (mis, "references", ids["experiment"]) in await links(backend, mis)


async def test_a_mission_without_provenance_is_unchanged(backend):
    ids = await seed(backend)
    is_error, text = await create_mission(ids)
    assert not is_error, text
    read = await query("mission", ids["pid"], id=mission_id(text))
    assert all(read[field] is None for field in (*PROVENANCE, "linked_experiment_id"))


async def test_executor_target_is_free_text_not_an_enum(backend):
    ids = await seed(backend)
    is_error, text = await create_mission(ids, executor_target="a-tool-nobody-listed")
    assert not is_error, text


async def test_experiment_from_another_project_is_rejected_and_nothing_is_created(backend):
    ids = await seed(backend)
    async with backend["client"]() as unscoped:
        other = (await unscoped.post("/api/projects", json={"name": "Other"})).json()["id"]
    foreign = (await execute("create_experiment", other))["id"]
    is_error, text = await create_mission(ids, linked_experiment_id=foreign)
    assert is_error and "linked_experiment_id" in text and "not found" in text
    async with backend["client"](ids["pid"]) as rest:
        assert (await rest.get("/api/missions")).json() == []


@pytest.mark.parametrize("bad", ["HEAD", "not-a-sha", "12345"])
async def test_commit_must_look_like_a_commit(backend, bad):
    ids = await seed(backend)
    is_error, text = await create_mission(ids, base_commit_sha=bad)
    assert is_error and "base_commit_sha" in text and "API error" not in text


async def test_update_moves_the_single_experiment_link(backend):
    ids = await seed(backend)
    _, text = await create_mission(ids, linked_experiment_id=ids["experiment"])
    mis = mission_id(text)
    second = (await execute("create_experiment", ids["pid"]))["id"]
    is_error, text = await call(
        "rka_execute",
        operation="update_mission",
        project_id=ids["pid"],
        mission_id=mis,
        linked_experiment_id=second,
        executor_target="claude_code",
    )
    assert not is_error, text
    read = await query("mission", ids["pid"], id=mis)
    assert read["linked_experiment_id"] == second and read["executor_target"] == "claude_code"
    edges = await links(backend, mis)
    assert (mis, "references", second) in edges
    assert (mis, "references", ids["experiment"]) not in edges


def report_args(ids: dict, mis: str, **overrides) -> dict:
    return {
        "operation": "submit_report",
        "project_id": ids["pid"],
        "mission_id": mis,
        "summary": "Ran the frozen workload once.",
        "executor_meta": {
            "tool": "codex",
            "model": "synthetic-model",
            "session_id": "thread-123",
            "exit_status": "completed",
            "commands_run": ["pytest -q", "python bench.py"],
        },
        "commit_sha": SHA_HEAD,
        "modified_files": ["bench.py", "results/metrics.json"],
        "run_ids": [ids["run"]],
        "observation_ids": [ids["observation"]],
        "artifact_refs": [{"path": "results/metrics.json", "description": "raw metrics"}],
        **overrides,
    }


async def test_report_carries_typed_execution_evidence_and_links_it(backend):
    ids = await seed(backend)
    _, text = await create_mission(ids, base_commit_sha=SHA_BASE)
    mis = mission_id(text)

    is_error, text = await call("rka_execute", **report_args(ids, mis))
    assert not is_error, text

    report = await query("report", ids["pid"], id=mis)
    assert report["commit_sha"] == SHA_HEAD
    assert report["executor_meta"]["exit_status"] == "completed"
    assert report["executor_meta"]["commands_run"] == ["pytest -q", "python bench.py"]
    assert report["modified_files"] == ["bench.py", "results/metrics.json"]
    assert report["run_ids"] == [ids["run"]] and report["observation_ids"] == [ids["observation"]]
    assert report["artifact_refs"][0]["path"] == "results/metrics.json"

    # The three commit fields stay distinct.
    read = await query("mission", ids["pid"], id=mis)
    assert read["base_commit_sha"] == SHA_BASE and read["report"]["commit_sha"] == SHA_HEAD

    edges = await links(backend, mis)
    assert (mis, "produced", ids["run"]) in edges
    assert (mis, "produced", ids["observation"]) in edges


async def test_report_naming_unknown_evidence_is_refused_whole(backend):
    ids = await seed(backend)
    _, text = await create_mission(ids)
    mis = mission_id(text)
    is_error, text = await call(
        "rka_execute", **report_args(ids, mis, run_ids=[ids["run"], "run_DOESNOTEXIST"])
    )
    assert is_error and "API error 422" in text and "run_ids" in text
    read = await query("mission", ids["pid"], id=mis)
    assert read["status"] == "pending" and read["report"] is None
    assert await links(backend, mis) == {(ids["decision"], "motivated", mis)}


async def test_identical_report_retry_is_accepted_and_a_different_one_is_not(backend):
    ids = await seed(backend)
    _, text = await create_mission(ids)
    mis = mission_id(text)
    first = report_args(ids, mis, run_ids=[ids["run"], ids["run"]])  # duplicate is normalized
    assert not (await call("rka_execute", **first))[0]
    assert not (await call("rka_execute", **first))[0]
    is_error, text = await call("rka_execute", **report_args(ids, mis, commit_sha=SHA_BASE))
    assert is_error and "cannot be overwritten" in text
    assert json.loads(json.dumps(await query("report", ids["pid"], id=mis)))["run_ids"] == [
        ids["run"]
    ]


async def test_a_plain_report_still_works(backend):
    ids = await seed(backend)
    _, text = await create_mission(ids)
    mis = mission_id(text)
    is_error, text = await call(
        "rka_execute",
        operation="submit_report",
        project_id=ids["pid"],
        mission_id=mis,
        summary="Nothing structured to report.",
    )
    assert not is_error, text
    report = await query("report", ids["pid"], id=mis)
    assert report["executor_meta"] is None and report["run_ids"] is None


async def test_an_unsupported_link_type_is_an_error_not_a_dropped_edge(backend):
    """The link table rejects unknown types; that must not pass silently."""
    from rka.services.base import BaseService, EntityLinkValidationError

    assert "references" in BaseService._LINK_TYPES and "executes" not in BaseService._LINK_TYPES
    ids = await seed(backend)
    _, text = await create_mission(ids)
    async with backend["client"](ids["pid"]) as rest:
        response = await rest.get(f"/api/graph/ego/{mission_id(text)}", params={"depth": 1})
    assert response.status_code == 200
    with pytest.raises(EntityLinkValidationError):
        await BaseService.add_link(  # the check runs before any database access
            object.__new__(BaseService), "mission", "mis_x", "executes", "experiment", "exp_x"
        )


async def test_empty_string_unlinks_the_experiment_and_null_leaves_it(backend):
    ids = await seed(backend)
    _, text = await create_mission(ids, linked_experiment_id=ids["experiment"])
    mis = mission_id(text)
    async with backend["client"](ids["pid"]) as rest:
        unchanged = await rest.put(
            f"/api/missions/{mis}", json={"linked_experiment_id": None, "phase": "test"}
        )
        assert unchanged.status_code == 200
        assert unchanged.json()["linked_experiment_id"] == ids["experiment"]
        cleared = await rest.put(f"/api/missions/{mis}", json={"linked_experiment_id": ""})
        assert cleared.status_code == 200, cleared.text
        assert cleared.json()["linked_experiment_id"] is None
    assert (mis, "references", ids["experiment"]) not in await links(backend, mis)


async def test_setting_the_same_experiment_again_keeps_the_existing_edge(backend, tmp_path):
    import sqlite3

    ids = await seed(backend)
    _, text = await create_mission(ids, linked_experiment_id=ids["experiment"])
    mis = mission_id(text)

    def edge():
        connection = sqlite3.connect(tmp_path / "evidence-loop.db")
        try:
            return connection.execute(
                "SELECT id, created_by FROM entity_links WHERE source_id = ? AND link_type = 'references'",
                [mis],
            ).fetchall()
        finally:
            connection.close()

    before = edge()
    assert len(before) == 1
    async with backend["client"](ids["pid"]) as rest:
        again = await rest.put(
            f"/api/missions/{mis}",
            params={"actor": "pi"},
            json={"linked_experiment_id": ids["experiment"]},
        )
        assert again.status_code == 200, again.text
    assert edge() == before


async def test_provenance_dicts_cannot_override_the_tools_own_arguments(backend):
    """The legacy handlers take provenance as a dict; it must carry only that."""
    import rka.mcp.server as server

    ids = await seed(backend)
    _, text = await create_mission(ids)
    mis = mission_id(text)
    with pytest.raises(ValueError, match="unsupported key"):
        await server.rka_update_mission(
            mis,
            provenance_fields={"status": "cancelled", "objective": "INJECTED"},
            project_id=ids["pid"],
        )
    with pytest.raises(ValueError, match="unsupported key"):
        await server.rka_submit_report(
            mis,
            summary="real",
            execution={"summary": "OVERRIDDEN"},
            project_id=ids["pid"],
        )
    with pytest.raises(ValueError, match="unsupported key"):
        await server.rka_create_mission(
            "test",
            "real",
            motivated_by_decision=ids["decision"],
            provenance_fields={"objective": "INJECTED"},
            project_id=ids["pid"],
        )
    read = await query("mission", ids["pid"], id=mis)
    assert read["status"] == "pending" and read["report"] is None
    assert read["objective"] == "Measure latency under the frozen workload."
    # The allowed keys still pass.
    await server.rka_update_mission(
        mis, provenance_fields={"executor_target": "codex"}, project_id=ids["pid"]
    )
    assert (await query("mission", ids["pid"], id=mis))["executor_target"] == "codex"


async def test_the_same_commit_in_another_case_is_the_same_report(backend):
    ids = await seed(backend)
    _, text = await create_mission(ids)
    mis = mission_id(text)
    assert not (await call("rka_execute", **report_args(ids, mis, commit_sha=SHA_HEAD)))[0]
    is_error, text = await call("rka_execute", **report_args(ids, mis, commit_sha=SHA_HEAD.upper()))
    assert not is_error, text
    assert (await query("report", ids["pid"], id=mis))["commit_sha"] == SHA_HEAD


async def test_prefixed_content_hash_is_accepted(backend):
    ids = await seed(backend)
    _, text = await create_mission(ids)
    args = report_args(
        ids,
        mission_id(text),
        artifact_refs=[
            {"path": "results/metrics.json", "content_hash": "sha256:" + "ab" * 32},
        ],
    )
    is_error, text = await call("rka_execute", **args)
    assert not is_error, text


async def test_malformed_stored_session_ref_does_not_break_mission_reads(backend, tmp_path):
    import sqlite3

    ids = await seed(backend)
    _, text = await create_mission(ids, session_ref={"tool": "codex", "session_id": "t-1"})
    mis = mission_id(text)
    connection = sqlite3.connect(tmp_path / "evidence-loop.db")
    try:
        connection.execute("UPDATE missions SET session_ref = ? WHERE id = ?", ['{"tool": 3}', mis])
        connection.commit()
    finally:
        connection.close()
    read = await query("mission", ids["pid"], id=mis)
    assert read["session_ref"] is None
    assert any("session_ref_parse_error" in warning for warning in read["consistency_warnings"])
    async with backend["client"](ids["pid"]) as rest:
        assert (await rest.get("/api/missions")).status_code == 200


async def test_typed_update_can_unlink_the_experiment(backend):
    ids = await seed(backend)
    _, text = await create_mission(ids, linked_experiment_id=ids["experiment"])
    mis = mission_id(text)
    is_error, text = await call(
        "rka_execute",
        operation="update_mission",
        project_id=ids["pid"],
        mission_id=mis,
        linked_experiment_id="",
    )
    assert not is_error, text
    assert (await query("mission", ids["pid"], id=mis))["linked_experiment_id"] is None
