"""Issue #183: every operation declares how its result is to be parsed.

The declared ``result_format`` is checked against a live call: each operation
in the default index is driven through the typed MCP tools into a real
in-process REST application, using its own published example with seeded ids
substituted.
"""

from __future__ import annotations

import json
import re

from mcp import types

import rka.mcp.server as server
from rka.mcp.operations_schema import (
    JSON_RESULT_OPERATIONS,
    OPERATIONS_SCHEMA,
    TEXT_RESULT_OPERATIONS,
    operation_contract_disposition,
)
from tests.test_mcp.test_evidence_loop_e2e import NOTE, OMIT, backend, execute  # noqa: F401

ID = re.compile(r"^(jrn|dec|lit|mis|clm|ecl|chk|exp|run|obs|icd|src|hk|scn|prj|proj)_[0-9A-Za-z.]+$")


async def raw_call(tool: str, **args) -> tuple[bool, str]:
    request = types.CallToolRequest(
        params=types.CallToolRequestParams(name=tool, arguments={"args": args})
    )
    result = (await server.mcp._mcp_server.request_handlers[types.CallToolRequest](request)).root
    text = "\n".join(b.text for b in result.content if isinstance(b, types.TextContent))
    return bool(result.isError), text


def observed_format(text: str) -> str:
    try:
        return "json" if isinstance(json.loads(text), (dict, list)) else "text"
    except ValueError:
        return "text"


def substitute(value, ids: dict[str, str]):
    if isinstance(value, dict):
        return {key: substitute(item, ids) for key, item in value.items()}
    if isinstance(value, list):
        return [substitute(item, ids) for item in value]
    if isinstance(value, str):
        match = ID.match(value)
        if match:
            prefix = "prj" if match.group(1) == "proj" else match.group(1)
            return ids.get(prefix, value)
    return value


async def seed(backend) -> dict[str, str]:  # noqa: F811
    pid = backend["project_id"]
    ids = {"prj": pid}
    async with backend["client"](pid) as rest:
        async def post(path: str, body: dict) -> dict:
            response = await rest.post(path, json=body)
            assert response.status_code in (200, 201), f"{path}: {response.text}"
            return response.json()

        ids["jrn"] = (await post("/api/notes", {"content": NOTE}))["id"]
        ids["dec"] = (await post("/api/decisions", {
            "question": "Is latency acceptable?", "phase": "test", "decided_by": "pi",
            "kind": "research_question",
        }))["id"]
        ids["lit"] = (await post("/api/literature", {
            "title": "Latency under load", "added_by": "brain",
        }))["id"]
        ids["mis"] = (await post("/api/missions", {
            "phase": "test", "objective": "Measure latency.",
            "motivated_by_decision": ids["dec"],
        }))["id"]
        ids["clm"] = (await post("/api/claims", {
            "source_entry_id": ids["jrn"], "claim_type": "evidence",
            "content": "The run measured 42 ms.",
        }))["id"]
        ids["ecl"] = (await post("/api/clusters", {
            "label": "latency", "research_question_id": ids["dec"],
        }))["id"]
        ids["ecl2"] = (await post("/api/clusters", {
            "label": "throughput", "research_question_id": ids["dec"],
        }))["id"]
        ids["chk"] = (await post("/api/checkpoints", {
            "mission_id": ids["mis"], "type": "decision",
            "description": "Proceed with option B?",
        }))["id"]
        ids["gate"] = (await post("/api/checkpoints", {
            "mission_id": ids["mis"], "type": "gate", "description": "Plan review.",
        }))["id"]
        ids["mis2"] = (await post("/api/missions", {
            "phase": "test", "objective": "A second mission.",
            "motivated_by_decision": ids["dec"],
        }))["id"]
    experiment = await execute("create_experiment", pid)
    run = await execute("create_experiment_run", pid, experiment_id=experiment["id"])
    run = await execute(
        "transition_experiment_run", pid, id=run["id"], expected_revision=run["revision"]
    )
    observation = await execute("record_experiment_observation", pid, run_id=run["id"])
    ids.update(exp=experiment["id"], run=run["id"], obs=observation["id"])
    for key, operation in (("src", "register_source"), ("hk", "hook_add"), ("hk2", "hook_add")):
        created = json.dumps(await execute(operation, pid))
        ids[key] = re.search(rf'"({key[:3].rstrip("2")}_[0-9A-Za-z]+)"', created).group(1)
    return ids


def arguments(operation: str, ids: dict[str, str], folder: str) -> dict:
    """The operation's first published example with real ids and paths."""
    args = substitute(dict(OPERATIONS_SCHEMA[operation]["examples"][0]["call"]), ids)
    if "project_id" in args:
        args["project_id"] = ids["prj"]
    # Two distinct records, or one the earlier calls have not consumed.
    if operation == "merge_clusters":
        args["source_ids"] = [ids["ecl"], ids["ecl2"]]
    if operation == "evaluate_gate":
        args["gate_id"] = ids["gate"]
    if operation == "update_mission_status":
        args["mission_id"] = ids["mis2"]
    if operation == "hook_delete":
        args["hook_id"] = ids["hk2"]
    if "folder_path" in args:
        args["folder_path"] = folder
    if isinstance(args.get("filters"), dict) and "folder_path" in args["filters"]:
        args["filters"] = {**args["filters"], "folder_path": folder}
    return args


CORE = sorted(
    name for name in OPERATIONS_SCHEMA
    if str(operation_contract_disposition(name)) == "core"
)

# Declared, but not reached by a published example on a freshly seeded
# project: each needs state the examples do not build (a staged candidate at
# a known revision, decision options, cluster members, a DOI lookup). Their
# format was read from the handler. An operation that starts succeeding here
# must be removed from this set, so the set cannot hide a wrong declaration.
NOT_EXERCISED = {
    "add_interpretation_hint", "admit_source_interpretation", "enrich_doi",
    "note_write_receipt", "record_directive_dependency", "record_pi_selection",
    "split_cluster", "transition_experiment", "transition_experiment_run",
    "triage_interpretation_candidate",
}


async def survey(backend, folder: str) -> dict[str, tuple[str, str]]:  # noqa: F811
    """operation -> (observed format or 'error', start of the result)."""
    ids = await seed(backend)
    found: dict[str, tuple[str, str]] = {}
    for operation in CORE:
        tool = OPERATIONS_SCHEMA[operation]["tool"]
        is_error, text = await raw_call(tool, **arguments(operation, ids, folder))
        found[operation] = ("error" if is_error else observed_format(text), text[:160])
    return found


def test_every_core_operation_declares_one_result_format():
    assert not JSON_RESULT_OPERATIONS & TEXT_RESULT_OPERATIONS
    assert JSON_RESULT_OPERATIONS | TEXT_RESULT_OPERATIONS == set(CORE)
    for name, entry in OPERATIONS_SCHEMA.items():
        expected = (
            "json" if name in JSON_RESULT_OPERATIONS
            else "text" if name in TEXT_RESULT_OPERATIONS else "unspecified"
        )
        assert entry["result_format"] == expected, name


async def test_live_results_match_the_declared_format(backend, tmp_path, monkeypatch):  # noqa: F811
    folder = tmp_path / "workspace"
    folder.mkdir()
    (folder / "notes.md").write_text("# Notes\n\nA short note.\n")
    monkeypatch.setenv("RKA_HOST_FILE_ROOTS", json.dumps([str(folder)]))
    found = await survey(backend, str(folder))

    wrong = {
        name: (OPERATIONS_SCHEMA[name]["result_format"], seen, start)
        for name, (seen, start) in found.items()
        if seen != "error" and seen != OPERATIONS_SCHEMA[name]["result_format"]
    }
    assert wrong == {}
    failed = {name: start for name, (seen, start) in found.items() if seen == "error"}
    assert set(failed) == NOT_EXERCISED, failed


async def test_describe_reports_the_result_format():
    for operation, expected in (("status", "text"), ("claim_scope", "json")):
        described = json.loads(await server.rka_describe(operation))
        assert described["result_format"] == expected


async def test_a_dispatch_level_error_is_a_tool_error_with_a_json_body(backend):  # noqa: F811
    # The typed schema allows an empty id; the dispatcher rejects it. This
    # used to come back as a successful result holding {"error": ...}.
    pid = backend["project_id"]
    is_error, text = await raw_call("rka_query", operation="entity", project_id=pid, id="")
    assert is_error, text
    body = json.loads(text[text.index("{"):])
    assert body["error"] == "missing_field" and "id is required" in body["message"]

    # A handler-level rejection is a tool error as well, not prose.
    is_error, text = await raw_call("rka_query", operation="entity", project_id=pid, id="zzz_1")
    assert is_error, text
    assert json.loads(text[text.index("{"):])["error"] == "unknown_id_prefix"


async def test_a_backend_error_is_a_tool_error(backend):  # noqa: F811
    is_error, text = await raw_call(
        "rka_query", operation="sources", project_id=backend["project_id"], id="src_missing"
    )
    assert is_error and "API error 404" in text


async def test_a_timeout_is_a_tool_error_not_a_result(backend, monkeypatch):  # noqa: F811
    import httpx

    async def timed_out(args):
        raise httpx.ReadTimeout("")

    monkeypatch.setattr(server, "_dispatch_query_typed", timed_out)
    is_error, text = await raw_call(
        "rka_query", operation="status", project_id=backend["project_id"]
    )
    assert is_error
    assert json.loads(text[text.index("{"):])["error"] == "api_timeout"


async def test_process_paper_accepts_the_shape_the_service_requires(backend):  # noqa: F811
    """The typed model used to demand a ``text`` key the service does not know."""
    ids = await seed(backend)
    base = {"operation": "process_paper", "project_id": ids["prj"], "lit_id": ids["lit"]}
    is_error, text = await raw_call("rka_execute", **base, annotations=[
        {"passage": "Self-attention relates all positions.", "claim_type": "evidence"},
    ])
    assert not is_error, text
    # An older caller's ``text`` is read as the passage.
    is_error, text = await raw_call("rka_execute", **base, annotations=[
        {"text": "Recurrence is not needed.", "claim_type": "result"},
    ])
    assert not is_error, text
    is_error, text = await raw_call("rka_execute", **base, annotations=[{"passage": "No type."}])
    assert is_error and "claim_type" in text
