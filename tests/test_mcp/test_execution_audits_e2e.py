"""Issue #220: append-only independent audits of executed work, end to end."""

from __future__ import annotations

import sqlite3

import pytest

from tests.test_mcp.test_evidence_loop_e2e import backend, call, execute, query  # noqa: F401
from tests.test_mcp.test_mission_provenance_e2e import (
    create_mission,
    mission_id,
    report_args,
    seed,
)


async def audit(pid: str, **args) -> tuple[bool, str]:
    base = {
        "operation": "record_execution_audit",
        "project_id": pid,
        "auditor_actor": "executor",
        "verdict": "verified",
        "summary": "Re-ran the metric code against the raw output.",
    }
    return await call("rka_execute", **{**base, **args})


async def reported_mission(backend, **mission_extra) -> dict:
    ids = await seed(backend)
    _, text = await create_mission(ids, **mission_extra)
    ids["mission"] = mission_id(text)
    is_error, text = await call("rka_execute", **report_args(ids, ids["mission"]))
    assert not is_error, text
    return ids


async def test_nothing_is_verified_until_someone_checks(backend):
    ids = await reported_mission(backend)
    assert (await query("mission", ids["pid"], id=ids["mission"]))["audit"][
        "status"
    ] == "unverified"
    assert (await query("experiment_runs", ids["pid"], id=ids["run"]))["audit"][
        "status"
    ] == "unverified"
    listed = await query("experiment_observations", ids["pid"], filters={"run_id": ids["run"]})
    assert [item["audit"]["status"] for item in listed] == ["unverified"]
    assert await query("execution_audits", ids["pid"]) == []


async def test_published_example_records_an_audit_and_reads_show_it(backend):
    ids = await reported_mission(backend)
    audit_record = await execute("record_execution_audit", ids["pid"], target_id=ids["run"])
    assert audit_record["id"].startswith("eau_")
    assert audit_record["verdict"] == "verified_with_caveats"
    assert [check["dimension"] for check in audit_record["checks"]] == [
        "metric_correctness",
        "baseline_fairness",
    ]

    run = await query("experiment_runs", ids["pid"], id=ids["run"])
    assert run["audit"]["status"] == "verified_with_caveats"
    assert run["audit"]["audit_id"] == audit_record["id"] and run["audit"]["audit_count"] == 1
    listed = await query(
        "experiment_runs", ids["pid"], filters={"experiment_id": ids["experiment"]}
    )
    assert listed[0]["audit"]["status"] == "verified_with_caveats"
    # The audit of a run says nothing about the mission or the observation.
    assert (await query("mission", ids["pid"], id=ids["mission"]))["audit"][
        "status"
    ] == "unverified"
    history = await execute_history(ids["pid"], "experiment_run", ids["run"])
    assert [item["id"] for item in history] == [audit_record["id"]]


async def execute_history(pid: str, target_type: str, target_id: str) -> list[dict]:
    return await query(
        "execution_audits", pid, filters={"target_type": target_type, "target_id": target_id}
    )


async def test_a_later_audit_is_the_current_state_and_history_is_kept(backend):
    ids = await reported_mission(backend)
    assert not (await audit(ids["pid"], target_type="mission", target_id=ids["mission"]))[0]
    is_error, text = await audit(
        ids["pid"],
        target_type="mission",
        target_id=ids["mission"],
        verdict="disputed",
        summary="The reported number does not match the raw file.",
        checks=[{"dimension": "reproducibility", "status": "fail", "note": "Off by 3 ms."}],
    )
    assert not is_error, text
    mission = await query("mission", ids["pid"], id=ids["mission"])
    assert mission["audit"]["status"] == "disputed" and mission["audit"]["audit_count"] == 2
    history = await execute_history(ids["pid"], "mission", ids["mission"])
    assert [item["verdict"] for item in history] == ["disputed", "verified"]
    # The report itself is untouched by either audit.
    assert mission["report"]["summary"] == "Ran the frozen workload once."


@pytest.mark.parametrize(
    ("executor", "auditor", "expected"),
    [
        ("codex", "claude_code", True),
        ("codex", "Codex", False),
        ("codex", None, None),
        (None, "claude_code", None),
    ],
)
async def test_independence_is_stated_and_never_assumed(backend, executor, auditor, expected):
    ids = await seed(backend)
    extra = {"executor_target": executor} if executor else {}
    _, text = await create_mission(ids, **extra)
    mis = mission_id(text)
    args = {"auditor_tool": auditor} if auditor else {}
    is_error, text = await audit(ids["pid"], target_type="mission", target_id=mis, **args)
    assert not is_error, text  # accepted in every case
    mission = await query("mission", ids["pid"], id=mis)
    assert mission["audit"]["independent"] is expected


async def test_independence_of_a_run_follows_the_mission_that_produced_it(backend):
    ids = await reported_mission(backend, executor_target="codex")
    for auditor, expected in (("codex", False), ("claude_code", True)):
        is_error, text = await audit(
            ids["pid"],
            target_type="experiment_observation",
            target_id=ids["observation"],
            auditor_tool=auditor,
        )
        assert not is_error, text
        listed = await query("experiment_observations", ids["pid"], id=ids["observation"])
        assert listed["audit"]["independent"] is expected


async def test_unknown_or_foreign_target_is_refused(backend):
    ids = await reported_mission(backend)
    is_error, text = await audit(
        ids["pid"], target_type="experiment_run", target_id="run_DOESNOTEXIST"
    )
    assert is_error and "API error 404" in text
    async with backend["client"]() as unscoped:
        other = (await unscoped.post("/api/projects", json={"name": "Other"})).json()["id"]
    is_error, text = await audit(other, target_type="experiment_run", target_id=ids["run"])
    assert is_error and "API error 404" in text
    # A run id is not a mission.
    is_error, text = await audit(ids["pid"], target_type="mission", target_id=ids["run"])
    assert is_error and "API error 404" in text
    assert await query("execution_audits", ids["pid"]) == []


async def test_cited_evidence_locator_must_exist(backend):
    ids = await reported_mission(backend)
    locator = await execute("add_evidence_locator", ids["pid"], observation_id=ids["observation"])
    is_error, text = await audit(
        ids["pid"],
        target_type="experiment_observation",
        target_id=ids["observation"],
        evidence_locators=[locator["id"]],
    )
    assert not is_error, text
    is_error, text = await audit(
        ids["pid"],
        target_type="experiment_observation",
        target_id=ids["observation"],
        evidence_locators=["elc_DOESNOTEXIST"],
    )
    assert is_error and "evidence_locators" in text


@pytest.mark.parametrize(
    "bad",
    [
        {"verdict": "approved"},
        {"target_type": "claim"},
        {"checks": [{"dimension": "vibes", "status": "pass"}]},
        {"summary": ""},
    ],
)
async def test_invalid_input_is_rejected_by_the_typed_schema(backend, bad):
    ids = await reported_mission(backend)
    is_error, text = await audit(
        ids["pid"], **{"target_type": "mission", "target_id": ids["mission"], **bad}
    )
    assert is_error and "rka_executeArguments" in text and "API error" not in text


async def test_audits_cannot_be_edited_or_deleted_in_the_database(backend, tmp_path):
    ids = await reported_mission(backend)
    record = await execute("record_execution_audit", ids["pid"], target_id=ids["run"])
    connection = sqlite3.connect(tmp_path / "evidence-loop.db")
    try:
        for statement in (
            "UPDATE execution_audits SET verdict = 'verified' WHERE id = ?",
            "DELETE FROM execution_audits WHERE id = ?",
        ):
            with pytest.raises(sqlite3.IntegrityError, match="append-only"):
                connection.execute(statement, [record["id"]])
    finally:
        connection.close()
    assert (await query("execution_audits", ids["pid"], id=record["id"]))["verdict"] == (
        "verified_with_caveats"
    )


async def test_deleting_the_project_removes_its_audits(backend, tmp_path):
    ids = await reported_mission(backend)
    await execute("record_execution_audit", ids["pid"], target_id=ids["run"])
    async with backend["client"](ids["pid"]) as rest:
        deleted = await rest.delete(f"/api/projects/{ids['pid']}", params={"confirm": "true"})
        assert deleted.status_code == 200, deleted.text
    connection = sqlite3.connect(tmp_path / "evidence-loop.db")
    try:
        assert connection.execute("SELECT COUNT(*) FROM execution_audits").fetchone()[0] == 0
    finally:
        connection.close()


def test_mcp_enum_aliases_match_the_rest_models():
    """The typed MCP schema and the REST model must accept the same values."""
    from typing import get_args

    from rka.mcp import _enums
    from rka.models import execution_audit as model

    for alias, source in (
        (_enums.AuditTargetTypeLit, model.AuditTargetType),
        (_enums.AuditVerdictLit, model.AuditVerdict),
        (_enums.AuditActorLit, model.AuditActor),
    ):
        assert get_args(alias) == get_args(source)


@pytest.mark.parametrize("field", ["summary", "target_id"])
async def test_blank_text_is_a_validation_error_not_a_server_error(backend, field):
    ids = await reported_mission(backend)
    is_error, text = await audit(
        ids["pid"], **{"target_type": "mission", "target_id": ids["mission"], field: "   "}
    )
    assert is_error and "API error 422" in text


async def test_blank_auditor_tool_is_unknown_not_independent(backend):
    ids = await reported_mission(backend, executor_target="codex")
    async with backend["client"](ids["pid"]) as rest:
        response = await rest.post(
            "/api/execution-audits",
            json={
                "target_type": "mission",
                "target_id": ids["mission"],
                "auditor_actor": "pi",
                "auditor_tool": "   ",
                "verdict": "verified",
                "summary": "Checked by hand.",
            },
        )
    assert response.status_code == 422, response.text


@pytest.mark.parametrize(
    ("executor", "auditor", "expected"),
    [
        ("codex", "Codex CLI", False),  # one name contains the other
        ("claude_code", "claude-code", False),  # punctuation is not a difference
        ("claude_code", "Claude Code", False),
        ("codex", "claude_code", True),
    ],
)
async def test_tool_names_are_compared_loosely_and_doubt_reads_as_not_independent(
    backend,
    executor,
    auditor,
    expected,
):
    ids = await seed(backend)
    _, text = await create_mission(ids, executor_target=executor)
    mis = mission_id(text)
    assert not (
        await audit(ids["pid"], target_type="mission", target_id=mis, auditor_tool=auditor)
    )[0]
    assert (await query("mission", ids["pid"], id=mis))["audit"]["independent"] is expected


async def test_independence_follows_provenance_recorded_after_the_audit(backend):
    """An audit made before the report must not keep a stale answer."""
    ids = await seed(backend)
    _, text = await create_mission(ids)  # executor not recorded yet
    mis = mission_id(text)
    for target_type, target_id in (("mission", mis), ("experiment_run", ids["run"])):
        assert not (
            await audit(
                ids["pid"],
                target_type=target_type,
                target_id=target_id,
                auditor_tool="codex",
            )
        )[0]
    assert (await query("mission", ids["pid"], id=mis))["audit"]["independent"] is None
    assert (await query("experiment_runs", ids["pid"], id=ids["run"]))["audit"][
        "independent"
    ] is None

    # The report now says codex did the work and produced that run.
    assert not (await call("rka_execute", **report_args(ids, mis)))[0]
    assert (await query("mission", ids["pid"], id=mis))["audit"]["independent"] is False
    assert (await query("experiment_runs", ids["pid"], id=ids["run"]))["audit"][
        "independent"
    ] is False
    history = await execute_history(ids["pid"], "experiment_run", ids["run"])
    assert history[0]["independent"] is False


async def test_mission_list_carries_audit_state(backend):
    ids = await reported_mission(backend)
    await create_mission(ids)
    assert not (await audit(ids["pid"], target_type="mission", target_id=ids["mission"]))[0]
    async with backend["client"](ids["pid"]) as rest:
        listed = (await rest.get("/api/missions")).json()
    states = {item["id"]: item["audit"]["status"] for item in listed}
    assert states[ids["mission"]] == "verified"
    assert sorted(states.values()) == ["unverified", "verified"]
