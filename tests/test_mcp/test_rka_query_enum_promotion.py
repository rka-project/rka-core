"""rka_query operation-discriminator enum promotion tests.

Originally the v2.7.0 PR-1 verb-discriminator tests. The v2.7.0a2 verb
tools (rka_record_note, rka_record_decision, rka_record_literature,
rka_mission, rka_checkpoint, rka_review, rka_session) were removed in Core
3.1 (ADR 0019); their typed replacements are covered by the operation-model
tests. What remains pins that ``rka_query``'s ``operation`` discriminator
is promoted to the rendered inputSchema so that:

  1. The LLM sees the valid operation set in the tool catalog without
     having to read the docstring.
  2. Strict-mode clients can validate the call BEFORE dispatch.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

import rka.mcp.server as _live_server


def _tool(name: str):
    tools = {t.name: t for t in asyncio.run(_live_server.mcp.list_tools())}
    return tools.get(name)


def _params(name: str) -> dict[str, Any]:
    t = _tool(name)
    assert t is not None, f"{name!r} not on tools/list"
    return t.input_schema


def _enum_for(name: str, param: str) -> list[str]:
    """Extract the JSON-schema enum array for a parameter.

    Handles three shapes:
      - Direct: {"properties": {"action": {"enum": [...], "type": "string"}}}
      - Nullable (Optional[Literal]): the schema renders as
        {"anyOf": [{"enum": [...], "type": "string"}, {"type": "null"}]}.
      - v2.7.0 typed-arg discriminated union: the verb's only top-level
        param is ``args`` (a Pydantic Union); the per-branch ``operation``
        Literal values are in the union's ``discriminator.mapping`` keys
        OR collected from each branch's ``$defs/<branch>/properties/<param>``.
    """
    params = _params(name)
    props = params.get("properties", {}) or {}
    prop = props.get(param)
    if prop is None:
        # v2.7.0 typed-arg case: union under ``args`` parameter.
        if "args" in props and param == "operation":
            args_prop = props["args"]
            disc = args_prop.get("discriminator", {})
            mapping = disc.get("mapping", {})
            if mapping:
                return sorted(mapping.keys())
        pytest.fail(f"parameter {param!r} missing on verb {name!r}; properties: {sorted(props)}")
    if "enum" in prop:
        return list(prop["enum"])
    # nullable / anyOf-wrapped
    for branch in prop.get("anyOf", []) or []:
        if "enum" in branch:
            return list(branch["enum"])
    pytest.fail(f"parameter {param!r} on verb {name!r} has no enum array; got schema: {prop!r}")


# ---------------------------------------------------------------------------
# rka_query.scope — 29+ read scopes (the design table calls for "29" but the
# actual literal carries a few more aliases). We pin the canonical core set.
# ---------------------------------------------------------------------------


_REQUIRED_QUERY_SCOPES = (
    "status",
    "context",
    "search",
    "entity",
    "journal",
    "literature",
    "mission",
    "report",
    "checkpoints",
    "decision_tree",
    "calibration_metrics",
    "hooks",
    "hook_executions",
    "research_map",
    "review_queue",
    "clusters",
    "claims",
    "graph",
    "ego_graph",
    "graph_stats",
    "graph_mermaid",
    "provenance",
    "multi_hop",
    "evidence",
    "freshness",
    "contradictions",
    "integrity",
    "pending_maintenance",
    "changelog",
    "bootstrap_review",
    "workspace_tree",
    "workspace_scan",
)


# Issue #178 — frozen Writer and shelved Agentic reads are not advertised by
# the default profile; RKA_COMPAT_OPERATIONS=1 restores them.
@pytest.mark.parametrize(
    "scope", ("brain_notifications", "manuscript", "summarize", "generate_summary")
)
def test_rka_query_default_profile_omits_non_core_scopes(scope: str) -> None:
    assert scope not in _enum_for("rka_query", "operation")


def test_rka_query_scope_promoted_to_enum() -> None:
    # v2.7.0a3 — discriminator parameter renamed from `scope` to
    # `operation`. The Literal set and enum-promotion semantics are
    # preserved.
    enum_vals = _enum_for("rka_query", "operation")
    assert enum_vals, "rka_query.operation has empty enum"


@pytest.mark.parametrize("scope", _REQUIRED_QUERY_SCOPES)
def test_rka_query_scope_includes(scope: str) -> None:
    """Every documented read scope must be in the rendered enum so the
    LLM doesn't have to guess from the docstring."""
    enum_vals = _enum_for("rka_query", "operation")
    assert scope in enum_vals, f"rka_query.operation missing {scope!r}; got {sorted(enum_vals)}"


def test_rka_query_scope_has_at_least_29_entries() -> None:
    """Design spec: 29 read scopes. The actual surface has more (some
    aliases were added) — we floor at 29."""
    enum_vals = _enum_for("rka_query", "operation")
    assert len(enum_vals) >= 29, (
        f"rka_query.operation has only {len(enum_vals)} entries; design floor is 29"
    )


# ---------------------------------------------------------------------------
# Required-field contracts — discriminators are REQUIRED on each verb.
# ---------------------------------------------------------------------------


def test_rka_query_args_discriminator_is_required() -> None:
    """The typed-args surface: ``args`` is required and its discriminator
    mapping carries the per-branch operation values (a silent default would
    lead to wrong-mode dispatch)."""
    params = _params("rka_query")
    props = params.get("properties", {}) or {}
    assert "args" in props, f"rka_query missing args property: {sorted(props)}"
    disc_map = props["args"].get("discriminator", {}).get("mapping", {})
    assert disc_map, f"rka_query args discriminator missing mapping; got: {props['args']!r}"
    assert "args" in (params.get("required") or []), "rka_query args param must be required"
