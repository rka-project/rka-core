"""Issue #211: review workflows report every write outcome; nothing is assumed.

All backends here are synthetic transports. No live RKA service is contacted.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path

import httpx
import pytest
from mcp import types

from rka.mcp.operations_schema import OPERATIONS_SCHEMA
from tests.test_mcp.test_hidden_failures import error_payload, rpc
from tests.test_mcp.shared_patch import patch_shared

MCP_DIR = Path(__file__).resolve().parents[2] / "rka" / "mcp"
# The code of rka/mcp/server.py now lives in server.py, core.py, prompts.py and
# handlers/*.py (#182); the guard scans all of them.
SERVER_SOURCES = [
    MCP_DIR / "server.py",
    MCP_DIR / "core.py",
    MCP_DIR / "prompts.py",
    *sorted((MCP_DIR / "handlers").glob("*.py")),
]


def _server_tree() -> ast.Module:
    body = []
    for path in SERVER_SOURCES:
        body += ast.parse(path.read_text(encoding="utf-8")).body
    return ast.Module(body=body, type_ignores=[])


async def _no_session_start(_project_id: str | None) -> None:
    return None


def backend(monkeypatch, *, fail=(), queue=(), queue_status=200, timeout_on=None):
    """Synthetic REST backend. ``fail`` maps a path to a status code."""
    import rka.mcp.server as server

    fail = dict(fail)
    requests: list[tuple[str, str, dict | None]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        body = json.loads(request.content) if request.content else None
        requests.append((request.method, path, body))
        if path == timeout_on:
            raise httpx.ReadTimeout("synthetic timeout", request=request)
        if path in fail:
            return httpx.Response(fail[path], json={"detail": "synthetic failure"})
        if request.method == "GET" and path == "/api/review-queue":
            if queue_status != 200:
                return httpx.Response(queue_status, json={"detail": "synthetic failure"})
            params = request.url.params
            assert params["flag"] == "potential_contradiction"
            start = int(params["offset"])
            return httpx.Response(200, json=list(queue)[start : start + int(params["limit"])])
        return httpx.Response(200, json={"id": path.rsplit("/", 1)[-1]})

    patch_shared(
        monkeypatch,
        "_client",
        lambda project_id=None: httpx.AsyncClient(
            transport=httpx.MockTransport(handle), base_url="http://synthetic"
        ),
    )
    patch_shared(monkeypatch, "_record_entity", lambda *args, **kwargs: None)
    # The session_start hook fires on the first call for a project in each MCP
    # process. These tests count the review writes exactly; whether the hook
    # request appeared among them depended on which tests ran first. The hook
    # is covered in tests/test_mcp/test_session_start_hook.py.
    patch_shared(monkeypatch, "_maybe_fire_session_start", _no_session_start)
    return server, requests


def text_of(result) -> str:
    return "\n".join(b.text for b in result.content if isinstance(b, types.TextContent))


def writes(requests):
    return [(method, path) for method, path, _ in requests if method != "GET"]


# --- resolve_contradiction ------------------------------------------------


async def test_documented_example_is_callable(monkeypatch):
    """The published example must run exactly as written."""
    server, requests = backend(monkeypatch, queue=[{"id": "rvq_1", "item_id": "ecl_01XYZ..."}])
    call = dict(OPERATIONS_SCHEMA["resolve_contradiction"]["examples"][0]["call"])
    call.pop("operation")
    call.pop("project_id")
    result = await rpc(server, "resolve_contradiction", **call)
    assert not result.is_error, result
    assert "clm_01OLD...: marked stale" in text_of(result)
    assert "Resolved review item rvq_1" in text_of(result)
    assert ("PUT", "/api/claims/clm_01OLD...", {"stale": True}) in requests


@pytest.mark.parametrize("surface", ["typed", "handler"])
@pytest.mark.parametrize("action", ["retire", "demote", "REJECT", ""])
async def test_unknown_claim_action_is_rejected_before_any_request(monkeypatch, surface, action):
    server, requests = backend(monkeypatch)
    actions = [{"id": "clm_a", "action": action}] if surface == "typed" else {"clm_a": action}
    result = await rpc(
        server,
        "resolve_contradiction",
        surface=surface,
        cluster_id="ecl_x",
        resolution="synthetic",
        claim_actions=actions,
    )
    assert result.is_error
    assert requests == []


async def test_handler_mapping_shape_still_works(monkeypatch):
    server, requests = backend(monkeypatch)
    result = await rpc(
        server,
        "resolve_contradiction",
        surface="handler",
        cluster_id="ecl_x",
        resolution="synthetic",
        claim_actions={"clm_a": "reject", "clm_b": "keep", "clm_c": "reframe"},
    )
    assert not result.is_error, result
    text = text_of(result)
    assert "clm_a: marked stale" in text and "clm_b: kept" in text
    assert "clm_c: flagged for re-extraction" in text
    assert writes(requests) == [("PUT", "/api/claims/clm_a")]


@pytest.mark.parametrize("status", [404, 422, 500])
async def test_failed_stale_write_is_not_reported_as_marked(monkeypatch, status):
    server, _ = backend(monkeypatch, fail={"/api/claims/clm_bad": status})
    result = await rpc(
        server,
        "resolve_contradiction",
        cluster_id="ecl_x",
        resolution="synthetic",
        claim_actions=[
            {"id": "clm_ok", "action": "reject"},
            {"id": "clm_bad", "action": "reject"},
        ],
    )
    payload = error_payload(result)
    assert payload["error"] == "contradiction_resolution_incomplete"
    assert payload["stale_claim_ids"] == ["clm_ok"]
    assert payload["errors"][0]["claim_id"] == "clm_bad"
    assert payload["errors"][0]["status_code"] == status
    assert "marked stale" not in text_of(result)


@pytest.mark.parametrize("status", [404, 500])
async def test_failed_claim_action_leaves_the_contradiction_flag_pending(monkeypatch, status):
    """Closing a review item is irreversible; never do it after a failed action."""
    server, requests = backend(
        monkeypatch,
        queue=[{"id": "rvq_1", "item_id": "ecl_x"}],
        fail={"/api/claims/clm_typo": status},
    )
    result = await rpc(
        server,
        "resolve_contradiction",
        cluster_id="ecl_x",
        resolution="synthetic",
        claim_actions=[{"id": "clm_typo", "action": "reject"}],
    )
    payload = error_payload(result)
    assert payload["resolved_review_item_ids"] == []
    assert writes(requests) == [("PUT", "/api/claims/clm_typo")]
    assert not any(path == "/api/review-queue" for _, path, _ in requests)


async def test_review_queue_lookup_failure_is_an_error(monkeypatch):
    server, _ = backend(monkeypatch, queue_status=500)
    result = await rpc(server, "resolve_contradiction", cluster_id="ecl_x", resolution="synthetic")
    payload = error_payload(result)
    assert payload["errors"] == [
        {"stage": "review_queue_lookup", "status_code": 500, "outcome": "unknown"}
    ]


async def test_matching_review_item_beyond_the_first_page_is_resolved(monkeypatch):
    queue = [{"id": f"rvq_{n}", "item_id": "ecl_other"} for n in range(150)]
    queue.append({"id": "rvq_target", "item_id": "ecl_x"})
    server, requests = backend(monkeypatch, queue=queue)
    result = await rpc(server, "resolve_contradiction", cluster_id="ecl_x", resolution="synthetic")
    assert not result.is_error, result
    assert writes(requests) == [("PUT", "/api/review-queue/rvq_target")]


async def test_failed_review_item_resolution_is_an_error(monkeypatch):
    server, _ = backend(
        monkeypatch,
        queue=[{"id": "rvq_1", "item_id": "ecl_x"}],
        fail={"/api/review-queue/rvq_1": 409},
    )
    result = await rpc(server, "resolve_contradiction", cluster_id="ecl_x", resolution="synthetic")
    payload = error_payload(result)
    assert payload["resolved_review_item_ids"] == []
    assert payload["errors"][0]["review_item_id"] == "rvq_1"


async def test_transport_failure_stops_later_writes(monkeypatch):
    server, requests = backend(monkeypatch, timeout_on="/api/claims/clm_a")
    result = await rpc(
        server,
        "resolve_contradiction",
        cluster_id="ecl_x",
        resolution="synthetic",
        claim_actions=[
            {"id": "clm_a", "action": "reject"},
            {"id": "clm_b", "action": "reject"},
        ],
    )
    payload = error_payload(result)
    assert [item["outcome"] for item in payload["outcomes"]] == ["unknown", "not_attempted"]
    assert len(requests) == 1


# --- review_cluster ---------------------------------------------------------


async def test_review_cluster_reports_unresolved_queue_item(monkeypatch):
    server, _ = backend(monkeypatch, fail={"/api/review-queue/rvq_missing": 404})
    result = await rpc(
        server,
        "review_cluster",
        cluster_id="ecl_x",
        confidence="moderate",
        synthesis="synthetic",
        resolve_queue_items=["rvq_ok", "rvq_missing"],
    )
    payload = error_payload(result)
    assert payload["error"] == "cluster_review_incomplete"
    assert payload["cluster_updated"] is True
    assert payload["resolved_review_item_ids"] == ["rvq_ok"]
    assert payload["errors"][0]["review_item_id"] == "rvq_missing"


async def test_review_cluster_success_text_is_unchanged(monkeypatch):
    server, _ = backend(monkeypatch)
    result = await rpc(
        server,
        "review_cluster",
        cluster_id="ecl_x",
        confidence="moderate",
        synthesis="synthetic",
        resolve_queue_items=["rvq_ok"],
    )
    assert not result.is_error, result
    assert text_of(result) == "Cluster ecl_x updated: confidence=moderate, synthesized_by=brain"


# --- review_claims ----------------------------------------------------------


@pytest.mark.parametrize("surface", ["typed", "handler"])
async def test_review_claims_failure_is_an_error_with_per_claim_outcomes(monkeypatch, surface):
    server, _ = backend(monkeypatch, fail={"/api/claims/clm_bad": 404})
    result = await rpc(
        server, "review_claims", surface=surface, claim_ids=["clm_ok", "clm_bad"], action="approve"
    )
    payload = error_payload(result)
    assert payload["error"] == "claim_review_incomplete"
    assert payload["reviewed_claim_ids"] == ["clm_ok"]
    assert payload["errors"][0] == {
        "stage": "claim_review",
        "claim_id": "clm_bad",
        "outcome": "rejected",
        "status_code": 404,
    }


async def test_review_claims_success_text_is_unchanged(monkeypatch):
    server, requests = backend(monkeypatch)
    result = await rpc(server, "review_claims", claim_ids=["clm_a", "clm_b"], action="reject")
    assert not result.is_error, result
    assert text_of(result) == "clm_a: rejectd\nclm_b: rejectd"
    assert requests[0][2] == {"stale": True, "verified": False}


async def test_adjust_without_an_override_is_rejected_before_any_request(monkeypatch):
    server, requests = backend(monkeypatch)
    result = await rpc(server, "review_claims", claim_ids=["clm_a"], action="adjust")
    assert result.is_error
    assert requests == []


async def test_handler_unknown_review_action_is_an_error(monkeypatch):
    server, requests = backend(monkeypatch)
    result = await rpc(
        server, "review_claims", surface="handler", claim_ids=["clm_a"], action="bless"
    )
    assert result.is_error
    assert requests == []


# --- guard --------------------------------------------------------------------

# Best-effort lifecycle hook fires. A hook failure must never fail the tool.
BEST_EFFORT_WRITERS = {"_maybe_fire_session_start", "rka_extract_claims"}
HTTP_WRITES = {"post", "put", "patch", "delete"}


def test_no_mcp_tool_discards_a_write_response():
    """An awaited write whose response is thrown away cannot report failure."""
    tree = _server_tree()
    offenders = []
    for function in ast.walk(tree):
        if not isinstance(function, (ast.AsyncFunctionDef, ast.FunctionDef)):
            continue
        for node in ast.walk(function):
            if not (isinstance(node, ast.Expr) and isinstance(node.value, ast.Await)):
                continue
            call = node.value.value
            if (
                isinstance(call, ast.Call)
                and isinstance(call.func, ast.Attribute)
                and call.func.attr in HTTP_WRITES
                and isinstance(call.func.value, ast.Name)
                and call.func.value.id in {"c", "client"}
                and function.name not in BEST_EFFORT_WRITERS
            ):
                offenders.append(f"{function.name}:{node.lineno}")
    assert offenders == []
