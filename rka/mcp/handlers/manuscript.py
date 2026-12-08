"""Frozen manuscript and entity-resolution compatibility handlers.

Internal handlers reached through the typed ``rka_query`` / ``rka_execute``
dispatch; moved verbatim out of ``rka/mcp/server.py`` (#182).
``rka.mcp.server`` re-exports every name defined here.
"""

from __future__ import annotations

import json

from rka.mcp.result import (
    error_result,
)
from rka.mcp.core import (
    _client,
    _raise_with_detail,
    tool,
)


# ============================================================
# Manuscript and entity-resolution MCP adapters
# ============================================================
# These internal handlers are the REST-wiring layer for both the compatibility
# ``register_manuscript`` / ``manuscript`` operations and the canonical native
# manuscript aggregate exposed through the typed rka_query/rka_execute unions.
# They keep the dispatch layer thin.


@tool(category="manuscript")
async def rka_register_manuscript(
    venue: str,
    title: str,
    abstract: str | None = None,
    sections: list[str] | None = None,
    *,
    project_id: str,
) -> str:
    """Compatibility-register a manuscript.

    Creates the legacy ``jrn_`` manifest and its canonical native ``man_``
    aggregate.  The response includes both IDs and marks the journal ID as
    deprecated.  New callers should use ``create_manuscript`` through
    ``rka_execute``.

    Args:
        venue: Target venue (CHI, EMNLP, USENIX, IEEE-SP, NeurIPS, OSDI, Nature).
        title: Manuscript title (PI authored; stored verbatim).
        abstract: Optional manuscript abstract (PI authored; stored verbatim).
        sections: Optional initial section names; outlined status by default.
    """
    payload: dict[str, object] = {"venue": venue, "title": title}
    if abstract is not None:
        payload["abstract"] = abstract
    if sections is not None:
        payload["sections"] = sections
    async with _client(project_id) as c:
        r = await c.post("/api/manuscripts", json=payload)
        _raise_with_detail(r)
        data = r.json()
    return json.dumps(data, indent=2)


@tool(category="manuscript")
async def rka_get_manuscript(manuscript_id: str, *, project_id: str) -> str:
    """Read a manuscript by canonical ``man_`` or compatibility ``jrn_`` id.

    The route returns canonical-ID and deprecation metadata when a legacy
    journal alias is used.
    """
    async with _client(project_id) as c:
        r = await c.get(f"/api/manuscripts/{manuscript_id}")
        _raise_with_detail(r)
        data = r.json()
    return json.dumps(data, indent=2)


@tool(category="manuscript")
async def rka_resolve_entities(
    ids: list[str],
    include_sources: bool = False,
    include_edges: bool = False,
    *,
    project_id: str,
) -> str:
    """Resolve heterogeneous IDs with explicit same-project attestation."""
    payload = {
        "ids": ids,
        "include_sources": include_sources,
        "include_edges": include_edges,
    }
    async with _client(project_id) as c:
        r = await c.post("/api/entities/resolve", json=payload)
        _raise_with_detail(r)
        data = r.json()
    return json.dumps(data, indent=2)


@tool(category="manuscript")
async def rka_get_manuscript_context(
    manuscript_id: str,
    *,
    project_id: str,
) -> str:
    """Read the complete authoritative native manuscript aggregate."""
    async with _client(project_id) as c:
        r = await c.get(f"/api/manuscripts/{manuscript_id}/context")
        _raise_with_detail(r)
        data = r.json()
    return json.dumps(data, indent=2)


@tool(category="manuscript")
async def rka_get_manuscript_reference_manifest(
    manuscript_id: str,
    *,
    project_id: str,
) -> str:
    """Read active citation membership and its exact validation state."""
    async with _client(project_id) as c:
        r = await c.get(f"/api/manuscripts/{manuscript_id}/references")
        _raise_with_detail(r)
        data = r.json()
    return json.dumps(data, indent=2)


@tool(category="manuscript")
async def rka_get_manuscript_readiness(
    manuscript_id: str,
    target_phase: str = "drafting",
    *,
    project_id: str,
) -> str:
    """Evaluate evidence-linked readiness for a native lifecycle phase."""
    async with _client(project_id) as c:
        r = await c.get(
            f"/api/manuscripts/{manuscript_id}/readiness",
            params={"target_phase": target_phase},
        )
        _raise_with_detail(r)
        data = r.json()
    return json.dumps(data, indent=2)


@tool(category="manuscript")
async def rka_get_manuscript_spine(
    manuscript_id: str,
    *,
    project_id: str,
) -> str:
    """Export the deterministic manuscript projection of the native RKA spine."""
    async with _client(project_id) as c:
        r = await c.get(f"/api/manuscripts/{manuscript_id}/spine")
        _raise_with_detail(r)
        data = r.json()
    return json.dumps(data, indent=2)


@tool(category="manuscript")
async def rka_get_manuscript_outline(
    manuscript_id: str,
    *,
    project_id: str,
) -> str:
    """Read L2-L5 outline rationale, bindings, blockers, and checkpoint state."""
    async with _client(project_id) as c:
        r = await c.get(f"/api/manuscripts/{manuscript_id}/outline")
        _raise_with_detail(r)
        data = r.json()
    return json.dumps(data, indent=2)


@tool(category="manuscript")
async def rka_get_manuscript_writing_candidates(
    manuscript_id: str,
    *,
    project_id: str,
) -> str:
    """Discover claim candidates through reviewed clusters and research questions."""
    async with _client(project_id) as c:
        r = await c.get(f"/api/manuscripts/{manuscript_id}/writing-candidates")
        _raise_with_detail(r)
        data = r.json()
    return json.dumps(data, indent=2)


@tool(category="manuscript")
async def rka_changes_since(
    cursor: int = 0,
    limit: int = 100,
    *,
    project_id: str,
) -> str:
    """Page semantic project changes after an opaque monotonic cursor.

    The response includes both ``next_cursor`` (the final delivered row) and
    ``latest_cursor`` (the current same-project ledger head). Continue while
    ``has_more`` is true.
    """
    async with _client(project_id) as c:
        r = await c.get(
            "/api/changes",
            params={"cursor": cursor, "limit": limit},
        )
        _raise_with_detail(r)
        data = r.json()
    return json.dumps(data, indent=2)


@tool(category="manuscript")
async def rka_get_manuscript_impact(
    manuscript_id: str,
    since_cursor: int = 0,
    limit: int = 100,
    *,
    project_id: str,
) -> str:
    """Map changed dependencies to affected manuscript claims and units.

    The response preserves the cursor-page contract with ``next_cursor``,
    ``latest_cursor``, and ``has_more`` even when the current page has no
    manuscript-relevant changes.
    """
    async with _client(project_id) as c:
        r = await c.get(
            f"/api/manuscripts/{manuscript_id}/impact",
            params={"since_cursor": since_cursor, "limit": limit},
        )
        _raise_with_detail(r)
        data = r.json()
    return json.dumps(data, indent=2)


@tool(category="manuscript")
async def rka_create_native_manuscript(
    title: str,
    abstract: str | None = None,
    venue: str | None = None,
    phase: str = "planning",
    state: str = "active",
    workspace_ref: str | None = None,
    legacy_journal_id: str | None = None,
    *,
    project_id: str,
) -> str:
    """Create a planning/active manuscript without inferred ratification."""
    payload = {
        "title": title,
        "abstract": abstract,
        "venue": venue,
        "phase": phase,
        "state": state,
        "workspace_ref": workspace_ref,
        "legacy_journal_id": legacy_journal_id,
    }
    async with _client(project_id) as c:
        r = await c.post("/api/manuscripts/native", json=payload)
        _raise_with_detail(r)
        data = r.json()
    return json.dumps(data, indent=2)


@tool(category="manuscript")
async def rka_update_native_manuscript(
    manuscript_id: str,
    expected_revision: int,
    updates: dict,
    *,
    project_id: str,
) -> str:
    """Update descriptive metadata using optimistic concurrency.

    Lifecycle phase/state changes must use the readiness-gated transition
    operation.
    """
    allowed = {"title", "abstract", "venue", "workspace_ref"}
    unknown = sorted(set(updates) - allowed)
    if unknown:
        return error_result(
            {
                "error": "invalid_field",
                "message": f"unsupported manuscript update fields: {unknown}",
            }
        )
    if not updates:
        return error_result(
            {
                "error": "missing_field",
                "message": "at least one manuscript update field is required",
            }
        )
    payload = {"expected_revision": expected_revision, **updates}
    async with _client(project_id) as c:
        r = await c.patch(
            f"/api/manuscripts/{manuscript_id}",
            json=payload,
        )
        _raise_with_detail(r)
        data = r.json()
    return json.dumps(data, indent=2)


@tool(category="manuscript")
async def rka_upsert_argument_spine(
    manuscript_id: str,
    expected_revision: int,
    spine: dict,
    *,
    project_id: str,
) -> str:
    """Report the deprecated agent-direct spine mutation contract.

    Create an attributed ``argument_spine_replace`` semantic proposal instead;
    a PI or web user performs the separate apply transition.
    """
    return error_result(
        {
            "error": "deprecated_operation",
            "operation": "upsert_argument_spine",
            "message": (
                "Agent-direct argument-spine replacement is not permitted. "
                "Prepare context with prepare_semantic_patch_context, then "
                "create an attributed argument_spine_replace proposal with "
                "create_semantic_patch_proposal; a PI or web user applies it "
                "in a separate transition."
            ),
            "replacement_operations": [
                "prepare_semantic_patch_context",
                "create_semantic_patch_proposal",
                "apply_semantic_patch_proposal",
            ],
            "received": {
                "manuscript_id": manuscript_id,
                "expected_revision": expected_revision,
                "spine_keys": sorted(spine),
                "project_id": project_id,
            },
        }
    )


@tool(category="manuscript")
async def rka_replace_manuscript_reference_manifest(
    manuscript_id: str,
    expected_revision: int,
    members: list[dict],
    *,
    project_id: str,
) -> str:
    """Atomically replace the manuscript's authoritative citation set."""
    async with _client(project_id) as c:
        r = await c.put(
            f"/api/manuscripts/{manuscript_id}/references",
            json={
                "expected_revision": expected_revision,
                "members": members,
            },
        )
        _raise_with_detail(r)
        data = r.json()
    return json.dumps(data, indent=2)


@tool(category="manuscript")
async def rka_ratify_manuscript_claim(
    manuscript_id: str,
    claim_ref: str,
    expected_revision: int,
    decision_id: str,
    claim_version: int | None = None,
    ratified_at: str | None = None,
    *,
    project_id: str,
) -> str:
    """Bind an exact manuscript-claim version to an explicit PI decision."""
    payload = {
        "expected_revision": expected_revision,
        "decision_id": decision_id,
    }
    if claim_version is not None:
        payload["claim_version"] = claim_version
    if ratified_at is not None:
        payload["ratified_at"] = ratified_at
    async with _client(project_id) as c:
        r = await c.post(
            f"/api/manuscripts/{manuscript_id}/claims/{claim_ref}/ratifications",
            json=payload,
        )
        _raise_with_detail(r)
        data = r.json()
    return json.dumps(data, indent=2)


@tool(category="manuscript")
async def rka_transition_manuscript_phase(
    manuscript_id: str,
    expected_revision: int,
    target_phase: str,
    target_state: str | None = None,
    *,
    project_id: str,
) -> str:
    """Run server-side readiness gates and transition manuscript phase."""
    payload = {
        "expected_revision": expected_revision,
        "target_phase": target_phase,
    }
    if target_state is not None:
        payload["target_state"] = target_state
    async with _client(project_id) as c:
        r = await c.post(
            f"/api/manuscripts/{manuscript_id}/transition",
            json=payload,
        )
        _raise_with_detail(r)
        data = r.json()
    return json.dumps(data, indent=2)


@tool(category="manuscript")
async def rka_create_native_manuscript_checkpoint(
    manuscript_id: str,
    expected_revision: int,
    kind: str,
    unit_id: str | None = None,
    supersedes_id: str | None = None,
    *,
    project_id: str,
) -> str:
    """Create a pending native manuscript checkpoint."""
    payload = {
        "expected_revision": expected_revision,
        "kind": kind,
    }
    if unit_id is not None:
        payload["unit_id"] = unit_id
    if supersedes_id is not None:
        payload["supersedes_id"] = supersedes_id
    async with _client(project_id) as c:
        r = await c.post(
            f"/api/manuscripts/{manuscript_id}/checkpoints",
            json=payload,
        )
        _raise_with_detail(r)
        data = r.json()
    return json.dumps(data, indent=2)


@tool(category="manuscript")
async def rka_resolve_native_manuscript_checkpoint(
    checkpoint_id: str,
    expected_revision: int,
    decision_id: str,
    status: str,
    resolved_at: str,
    *,
    project_id: str,
) -> str:
    """Resolve a pending native manuscript checkpoint via a PI decision."""
    payload = {
        "expected_revision": expected_revision,
        "decision_id": decision_id,
        "status": status,
        "resolved_at": resolved_at,
    }
    async with _client(project_id) as c:
        r = await c.post(
            f"/api/manuscripts/checkpoints/{checkpoint_id}/resolve",
            json=payload,
        )
        _raise_with_detail(r)
        data = r.json()
    return json.dumps(data, indent=2)


@tool(category="manuscript")
async def rka_record_manuscript_verification_attestation(
    manuscript_id: str,
    expected_revision: int,
    attestation: dict,
    *,
    project_id: str,
) -> str:
    """Append an immutable multidimensional claim-verification attestation."""
    async with _client(project_id) as c:
        r = await c.post(
            f"/api/manuscripts/{manuscript_id}/verification-attestations",
            json={
                "expected_revision": expected_revision,
                "attestation": attestation,
            },
        )
        _raise_with_detail(r)
        data = r.json()
    return json.dumps(data, indent=2)


@tool(category="literature")
async def rka_get_reference_validation_status(
    manuscript_id: str,
    job_id: str,
    *,
    project_id: str,
) -> str:
    """Read one historical project- and manuscript-scoped validation job.

    Pending and in-progress responses contain job metadata; a completed
    response additionally carries ``result``, while a failed response carries
    ``error``. Core no longer initiates or executes reference validation;
    external Writer or client workflows may perform verification separately.
    """
    async with _client(project_id) as c:
        r = await c.get(f"/api/manuscripts/{manuscript_id}/reference-validations/{job_id}")
        _raise_with_detail(r)
        data = r.json()
    return json.dumps(data, indent=2)
