"""Dispatch surface tests (v2.7.0a3 Cloudflare / Notion pattern, Core 3.1).

Pins the load-bearing architecture: the startup surface is the 3-tool
typed dispatch — rka_query (reads) + rka_execute (writes) + rka_describe
(schema lookup) — plus the two package-only skill reads.

Core 3.1 (ADR 0019) removed the navigator (rka_load_tools, rka_help,
rka_list_tools), the v2.7.0a2 verb tools and the RKA_LEGACY_TOOLS switch.
The ~165 handlers behind the dispatch remain as internal functions in
``_TOOL_REGISTRY``; no client can list or load them.

Before 3.1 these tests reloaded ``rka.mcp.server`` under different
RKA_LEGACY_TOOLS values. With the switch gone there is one surface, so the
module is imported once.
"""

from __future__ import annotations

import asyncio
import json

import pytest

import rka.mcp.server as server
from tests.test_mcp.tool_errors import tool_error_body, tool_error_body_sync  # noqa: F401

STARTUP_TOOLS = {"rka_query", "rka_execute", "rka_describe", "rka_list_skills", "rka_read_skill"}

# Removed in Core 3.1 (ADR 0019): the navigator, the v2.7.0a2 verbs and
# rka_ask. rka_apply/reject_semantic_patch_proposal were on the original
# list but are reached by typed operations, so they stay as handlers.
REMOVED_TOOLS = (
    "rka_load_tools",
    "rka_help",
    "rka_list_tools",
    "rka_record_note",
    "rka_record_decision",
    "rka_record_literature",
    "rka_mission",
    "rka_checkpoint",
    "rka_review",
    "rka_session",
    "rka_ask",
)


def _listed() -> dict:
    return {t.name: t for t in asyncio.run(server.mcp.list_tools())}


def test_startup_surface_is_the_dispatch_tools_and_skill_reads() -> None:
    """tools/list carries exactly the 3 dispatch tools and the 2 skill reads,
    and the registry's ``startup`` flag agrees."""
    assert set(_listed()) == STARTUP_TOOLS
    startup = {n for n, r in server._TOOL_REGISTRY.items() if r["startup"]}
    assert startup == STARTUP_TOOLS


def test_startup_surface_count_is_five() -> None:
    """The startup count is exactly 5 (3 dispatch + 2 package-only reads)."""
    assert len(_listed()) == 5


def test_handlers_stay_internal() -> None:
    """Bookkeeper invariant: the handlers the dispatch routes to remain in
    the registry, and none of them is on tools/list."""
    listed = _listed()
    for name in (
        "rka_add_note",
        "rka_add_decision",
        "rka_create_mission",
        "rka_submit_checkpoint",
        "rka_submit_report",
        "rka_link_literature_to_zotero",
        "rka_ingest_document",
        "rka_get_status",
        "rka_get_context",
        "rka_get_research_map",
        "rka_apply_semantic_patch_proposal",
        "rka_reject_semantic_patch_proposal",
    ):
        assert name in server._TOOL_REGISTRY, f"handler {name!r} dropped from registry"
        assert server._TOOL_REGISTRY[name]["startup"] is False
        assert name not in listed, f"handler {name!r} is visible on tools/list"


@pytest.mark.parametrize("name", REMOVED_TOOLS)
def test_removed_tools_are_gone(name: str) -> None:
    assert name not in server._TOOL_REGISTRY
    assert not hasattr(server, name)
    assert name not in _listed()


def test_removed_switch_and_bodies_are_gone() -> None:
    for attribute in (
        "_LEGACY_TOOLS_ENABLED",
        "_DEMOTED_NAVIGATORS",
        "_rka_query_legacy_impl",
        "_rka_execute_legacy_impl",
    ):
        assert not hasattr(server, attribute), attribute


# ---------------------------------------------------------------------------
# alwaysLoad meta hint on the 3 dispatch tools
# ---------------------------------------------------------------------------


def test_three_tools_carry_alwaysload_meta() -> None:
    """The v2.7.0a2 alwaysLoad meta hint contract: the 3 dispatch tools
    must each register with ``_meta={"anthropic/alwaysLoad": True}`` so
    Claude Code's ToolSearch ranking is bypassed.
    """
    mcp_tools = _listed()
    for name in ("rka_query", "rka_execute", "rka_describe"):
        t = mcp_tools.get(name)
        assert t is not None, f"{name!r} not registered with FastMCP"
        meta = getattr(t, "meta", None) or {}
        assert meta.get("anthropic/alwaysLoad") is True, (
            f"{name!r} missing alwaysLoad meta hint; got: {meta!r}"
        )


# ---------------------------------------------------------------------------
# project_id scoping contract on the 3 dispatch tools
# ---------------------------------------------------------------------------


def test_query_execute_describe_are_scoped_correctly() -> None:
    """v2.7.0 NO-COMPROMISE typed-args contract:
      - rka_query takes a single ``args: QueryArgsUnion`` parameter.
        project_id lives INSIDE each per-operation Pydantic model
        (required for scoped reads, absent for unscoped list_projects /
        health).
      - rka_execute takes a single ``args: ExecuteArgsUnion`` parameter.
        project_id lives INSIDE each per-operation model (required for
        scoped writes, absent for unscoped create_project / reset_session).
      - rka_describe is UNSCOPED — no project_id at all (schema lookup).

    The v2.7.0a3 ``operation/project_id/**kw`` shape was deliberately
    collapsed in v2.7.0 Phase 3 — the discriminated union renders the
    full per-branch enum + required-fields surface to the LLM via
    FastMCP's JSON Schema oneOf rendering, so project_id requirement
    is now enforced at the schema layer per branch rather than as a
    verb-signature kwarg.
    """
    import inspect

    # rka_describe — no project_id parameter
    sig_describe = inspect.signature(server.rka_describe)
    assert "project_id" not in sig_describe.parameters, (
        f"rka_describe must not carry project_id (UNSCOPED schema lookup): {sig_describe}"
    )
    # rka_execute — typed-args surface: single ``args`` parameter.
    sig_execute = inspect.signature(server.rka_execute)
    assert "args" in sig_execute.parameters, (
        f"rka_execute must declare typed args parameter: {sig_execute}"
    )
    args_execute = sig_execute.parameters["args"]
    assert args_execute.kind in (
        inspect.Parameter.POSITIONAL_OR_KEYWORD,
        inspect.Parameter.KEYWORD_ONLY,
    ), f"rka_execute.args must be POSITIONAL_OR_KEYWORD; got {args_execute.kind!r}"
    # rka_query — typed-args surface: single ``args`` parameter.
    sig_query = inspect.signature(server.rka_query)
    assert "args" in sig_query.parameters, (
        f"rka_query must declare typed args parameter: {sig_query}"
    )
    # Verify project_id is REQUIRED on a scoped Execute branch (the
    # contract now lives at the model layer).
    from rka.mcp.operation_args import RecordDecisionArgs

    pid_field = RecordDecisionArgs.model_fields["project_id"]
    assert pid_field.is_required(), (
        f"RecordDecisionArgs.project_id must be required (kwarg-only at "
        f"the model layer); got: {pid_field}"
    )


# ---------------------------------------------------------------------------
# rka_describe behavior — schema lookup returns useful per-op detail
# ---------------------------------------------------------------------------


def test_describe_returns_useful_schema_for_record_decision() -> None:
    """rka_describe(operation='record_decision') must return a payload
    that mentions the four load-bearing fields callers need to know
    about: question, chosen, rationale, related_journal. These are
    the provenance-discipline-required fields surfaced via the
    Phase-X²' hardening; they should be discoverable here too.
    """
    out = asyncio.run(server.rka_describe(operation="record_decision"))
    # rka_describe returns JSON. Parse it.
    data = json.loads(out)
    # No error.
    assert "error" not in data, f"rka_describe('record_decision') returned an error: {data}"
    # Operation echoed back.
    assert data.get("operation") == "record_decision"
    # Required fields list contains the canonical names.
    blob = json.dumps(data).lower()
    for required in ("question", "chosen", "rationale", "related_journal"):
        assert required in blob, (
            f"rka_describe('record_decision') response missing "
            f"reference to {required!r}: {blob[:300]}"
        )


def test_describe_returns_useful_schema_for_read_op() -> None:
    """rka_describe(operation='status') must route through the read
    path and identify rka_query as the dispatching tool."""
    out = asyncio.run(server.rka_describe(operation="status"))
    data = json.loads(out)
    assert "error" not in data, data
    # The describe payload uses `tool` to name the parent dispatcher.
    # For read operations it's rka_query; for write operations
    # rka_execute. Both shapes are returned by the operations_schema
    # module's DESCRIBE_TABLE entries.
    assert data.get("tool") == "rka_query", (
        f"rka_describe(status) should identify rka_query as the "
        f"dispatching tool; got tool={data.get('tool')!r}"
    )
    # Schema includes signature + required_fields for the LLM.
    assert "signature" in data
    assert "required_fields" in data


def test_describe_unknown_operation_returns_structured_error() -> None:
    """Unknown operations don't crash — they return a structured
    {error, hint} JSON so the LLM caller can self-correct."""
    data = tool_error_body_sync(server.rka_describe(operation="not_a_real_op"))
    assert data.get("error") == "unknown_operation", (
        f"rka_describe(<unknown>) should return unknown_operation; got: {data}"
    )


def test_describe_no_arg_returns_full_catalog() -> None:
    """rka_describe() with no operation returns the compact catalog for browsing.

    v2.7.0 NO-COMPROMISE compromise-#3 mitigation: the catalog is now
    a compact ``{rka_query: "op1, op2, ...", rka_execute: "op1, ...",
    total: N}`` shape (<250 tokens) — the full per-op schema is
    reachable via the FastMCP-rendered ``inputSchema`` of rka_query /
    rka_execute (each branch has per-op required + enum arrays), or
    via ``rka_describe('<op_name>')``.
    """
    out = asyncio.run(server.rka_describe())
    data = json.loads(out)
    # The catalog response carries compact rka_query + rka_execute
    # name lists + a total count.
    assert "rka_query" in data, data
    assert "rka_execute" in data, data
    assert "total" in data, data
    # Sanity: non-trivial number of operations.
    assert data["total"] >= 70, (
        f"rka_describe() returned only {data['total']} operations; "
        f"expected ≥ 70 across rka_query + rka_execute."
    )
    # Sample operation names visible in each tool's string.
    assert "status" in data["rka_query"], (
        f"rka_query catalog missing 'status': {data['rka_query'][:200]}"
    )
    assert "record_decision" in data["rka_execute"], (
        f"rka_execute catalog missing 'record_decision': {data['rka_execute'][:200]}"
    )


# ---------------------------------------------------------------------------
# rka_execute behavior — unknown operation + dispatch routing
# ---------------------------------------------------------------------------


def test_execute_unknown_operation_returns_structured_error() -> None:
    """rka_execute with an out-of-enum operation is rejected at the
    typed-args layer.

    v2.7.0 NO-COMPROMISE: FastMCP/Pydantic rejects the call at the
    discriminator-union layer BEFORE the tool body runs (the v2.7.0
    pre-mortem compromise #1 mitigation). Behind it, the untyped
    ``dispatch_execute`` still answers an unknown operation with a
    structured error naming it (defense in depth).
    """
    import pydantic
    from pydantic import TypeAdapter

    from rka.mcp.operation_args import ExecuteArgsUnion
    from rka.mcp.verb_dispatch import dispatch_execute

    adapter = TypeAdapter(ExecuteArgsUnion)
    with pytest.raises(pydantic.ValidationError):
        adapter.validate_python({"operation": "not_a_real_op", "project_id": "prj_test"})

    data = json.loads(asyncio.run(dispatch_execute("not_a_real_op", project_id="prj_test")))
    assert data.get("error") in {"invalid_operation", "unknown_operation"}, data
    assert "not_a_real_op" in json.dumps(data).lower(), data


def test_execute_operation_enum_includes_load_bearing_ops() -> None:
    """The rka_execute operation enum must include every load-bearing
    write operation that callers (CLAUDE.md, orchestrator, skills)
    reference. Drift here means a write surface was silently
    dropped from the dispatch table."""
    # Pull the canonical write-ops tuple from verb_dispatch (single
    # source of truth, declared at rka/mcp/verb_dispatch.py:1679).
    from rka.mcp.verb_dispatch import EXECUTE_OPERATIONS

    must_have_ops = (
        "record_note",
        "record_decision",
        "record_literature",
        "create_mission",
        "submit_checkpoint",
        "submit_report",
        "ingest_document",
        "import_bibtex",
        "supersede_decision",
        "review_cluster",
        "extract_claims",
        "resolve_contradiction",
        "create_project",
        "reset_session",
    )
    for op in must_have_ops:
        assert op in EXECUTE_OPERATIONS, (
            f"rka_execute dispatch table missing operation {op!r}; "
            f"callers won't be able to invoke it through the 3-tool "
            f"surface."
        )
