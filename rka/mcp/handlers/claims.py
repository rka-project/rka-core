"""Claim extraction and cluster write handlers.

Internal handlers reached through the typed ``rka_query`` / ``rka_execute``
dispatch; moved verbatim out of ``rka/mcp/server.py`` (#182).
``rka.mcp.server`` re-exports every name defined here.
"""

from __future__ import annotations

import httpx
import json

from mcp.server.mcpserver.exceptions import (
    ToolError,
)
from typing import (
    Any,
)
from rka.mcp.result import (
    error_result,
)
from rka.mcp.core import (
    _client,
    _raise_with_detail,
    _record_entity,
    _strip_none,
    tool,
)


@tool(category="claims")
async def rka_add_interpretation_hint(
    candidate_id: str,
    related_candidate_id: str,
    kind: str,
    rationale: str,
    created_by: str,
    expected_revision: int,
    confidence: float = 0.5,
    *,
    project_id: str,
) -> str:
    """Record a typed duplicate/conflict hint between candidates."""
    async with _client(project_id) as c:
        response = await c.post(
            f"/api/interpretations/{candidate_id}/hints",
            json={
                "related_candidate_id": related_candidate_id,
                "kind": kind,
                "confidence": confidence,
                "rationale": rationale,
                "created_by": created_by,
                "expected_revision": expected_revision,
            },
        )
        _raise_with_detail(response)
    return json.dumps(response.json(), indent=2)


@tool(category="claims")
async def rka_extract_claims(
    entry_id: str,
    claims: list[dict],
    *,
    project_id: str,
) -> str:
    """Brain stages atomic interpretations from a journal entry.

    This compatibility operation no longer writes canonical ``clm_`` rows.
    It creates reviewable ``icd_`` candidates. Promote each candidate through
    ``triage_interpretation_candidate`` after checking its exact grounding.

    Args:
        entry_id: Source journal entry ID (e.g. jnl_...)
        claims: List of claim objects, each with:
            - claim_type: hypothesis, evidence, method, result, observation, assumption
            - text or content: The atomic candidate statement
            - confidence: 0.0-1.0 (default 0.5)
            - epistemic_kind: Optional explicit epistemic kind
    """
    created = []
    if any(cl.get("cluster_id") for cl in claims):
        return error_result(
            {
                "error": "candidate_not_claim",
                "message": (
                    "cluster_id cannot be assigned during interpretation staging; "
                    "promote the candidate, then assign the resulting clm_ id"
                ),
            }
        )
    async with _client(project_id) as c:
        for cl in claims:
            claim_type = cl["claim_type"]
            start = cl.get("source_offset_start")
            statement = cl.get("content") or cl.get("text")
            if not statement or not str(statement).strip():
                return error_result(
                    {
                        "error": "missing_field",
                        "message": "each extract_claims item requires non-empty text or content",
                    }
                )
            statement = str(statement).strip()
            epistemic_kind = cl.get("epistemic_kind") or {
                "hypothesis": "hypothesis",
                "observation": "observation",
                "evidence": "reported_fact",
                "result": "reported_fact",
                "method": "reported_fact",
                "assumption": "hypothesis",
            }.get(claim_type, "inference")
            payload = {
                "source_type": "journal",
                "source_id": entry_id,
                "locator_kind": "text_offset" if start is not None else "record",
                "locator_start": start,
                "locator_end": cl.get("source_offset_end"),
                "locator_value": None if start is not None else "full_record",
                "statement": statement,
                "epistemic_kind": epistemic_kind,
                "scope_conditions": cl.get("scope_conditions", []),
                "uncertainty": cl.get("uncertainty", "unknown"),
                "uncertainty_note": cl.get("uncertainty_note"),
                "falsifier": cl.get("falsifier"),
                "proposed_claim_type": claim_type,
                "created_by": "brain",
                "extraction_tool": "rka_execute.extract_claims",
                "extraction_model": cl.get("extraction_model"),
            }
            r = await c.post("/api/interpretations", json=_strip_none(payload))
            _raise_with_detail(r)
            result = r.json()
            created.append(result)
            _record_entity(
                "interpretation_candidate",
                result["id"],
                f"{epistemic_kind}: {statement[:60]}",
            )

    # Mission 2 — fire post_claim_extract via the server-side hook endpoint.
    # Composite event: payload carries entry_id + claim_ids[] (the spec shape).
    # Failures silent.
    try:
        async with _client(project_id) as c:
            await c.post(
                "/api/hooks/fire",
                json={
                    "event": "post_claim_extract",
                    "payload": {
                        "entry_id": entry_id,
                        "claim_ids": [],
                        "candidate_ids": [cl["id"] for cl in created],
                        "source": "brain",
                    },
                },
            )
    except Exception:
        pass

    lines = [f"Staged {len(created)} interpretation candidates from {entry_id}:"]
    for cl in created:
        lines.append(
            f"  [{cl['id']}] ({cl['epistemic_kind']}; proposed "
            f"{cl.get('proposed_claim_type') or 'unclassified'}) rev={cl['revision']}"
        )
        lines.append(f"    {cl['statement'][:200]}")
    return "\n".join(lines)


async def _attempt_writes(steps: list[tuple[dict, Any]]) -> list[dict]:
    """Run write requests in order and keep one outcome per request.

    ``steps`` pairs an identifying dict with a zero-argument coroutine factory.
    A transport failure is ``unknown`` (the write may have committed) and stops
    the remaining requests, which are reported as ``not_attempted``.
    """
    outcomes: list[dict] = []
    for index, (ident, send) in enumerate(steps):
        try:
            response = await send()
        except httpx.RequestError as exc:
            outcomes.append(
                {
                    **ident,
                    "outcome": "unknown",
                    "status_code": None,
                    "error": type(exc).__name__,
                }
            )
            outcomes.extend(
                {**later, "outcome": "not_attempted", "status_code": None}
                for later, _ in steps[index + 1 :]
            )
            break
        outcomes.append(
            {
                **ident,
                "outcome": "applied"
                if response.is_success
                else ("unknown" if response.is_server_error else "rejected"),
                "status_code": response.status_code,
            }
        )
    return outcomes


def _raise_incomplete_write(error: str, outcomes: list[dict], **context: Any) -> None:
    """Turn any non-applied outcome into an MCP tool error (isError=true).

    The payload keeps what was acknowledged, so a caller reconciles instead of
    blindly repeating a multi-request workflow that is not atomic.
    """
    errors = [item for item in outcomes if item["outcome"] != "applied"]
    if errors:
        raise ToolError(
            json.dumps(
                {
                    "error": error,
                    **context,
                    "outcomes": outcomes,
                    "errors": errors,
                    "retry_guidance": (
                        "Earlier acknowledged writes were not undone. Reconcile each "
                        "outcome before retrying; an unknown outcome may have committed."
                    ),
                }
            )
        )


async def _assign_cluster_claims(client, cluster_id: str, claim_ids: list[str]) -> list[dict]:
    """Retain per-request outcomes; a lost response is not proof of no write."""
    outcomes = []
    for index, claim_id in enumerate(claim_ids):
        try:
            response = await client.post(
                "/api/claims/edges",
                json={
                    "source_claim_id": claim_id,
                    "cluster_id": cluster_id,
                    "relation": "member_of",
                    "confidence": 0.5,
                },
            )
        except httpx.RequestError as exc:
            outcomes.append(
                {
                    "claim_id": claim_id,
                    "stage": "claim_assignment",
                    "outcome": "unknown",
                    "status_code": None,
                    "error": type(exc).__name__,
                }
            )
            outcomes.extend(
                {
                    "claim_id": remaining,
                    "stage": "claim_assignment",
                    "outcome": "not_attempted",
                    "status_code": None,
                }
                for remaining in claim_ids[index + 1 :]
            )
            break
        outcomes.append(
            {
                "claim_id": claim_id,
                "stage": "claim_assignment",
                "outcome": "assigned"
                if response.is_success
                else ("unknown" if response.is_server_error else "rejected"),
                "status_code": response.status_code,
            }
        )
    return outcomes


def _raise_cluster_write_failure(
    cluster_id: str,
    outcomes: list[dict],
    *,
    cluster_created: bool = False,
    update_error: dict | None = None,
) -> None:
    errors = [result for result in outcomes if result["outcome"] != "assigned"]
    if update_error is not None:
        errors.append(update_error)
    if errors:
        # Raising makes the actual MCP CallToolResult isError=true. Preserve
        # partial success so callers do not retry an already committed create.
        raise ToolError(
            json.dumps(
                {
                    "error": "cluster_write_incomplete",
                    "cluster_id": cluster_id,
                    "cluster_created": cluster_created,
                    "assigned_claim_ids": [
                        result["claim_id"] for result in outcomes if result["outcome"] == "assigned"
                    ],
                    "outcomes": outcomes,
                    "errors": errors,
                    "retry_guidance": (
                        "Reconcile this cluster and each claim outcome before retrying. "
                        "Do not recreate the cluster; an unknown outcome may have committed."
                    ),
                }
            )
        )


@tool(category="claims")
async def rka_create_cluster(
    label: str,
    research_question_id: str | None = None,
    synthesis: str | None = None,
    confidence: str = "emerging",
    claim_ids: list[str] | None = None,
    *,
    project_id: str,
) -> str:
    """Brain creates an evidence cluster and optionally assigns claims to it.

    Args:
        label: Short label for the cluster theme
        research_question_id: Decision ID (kind=research_question) this cluster addresses
        synthesis: Brain's synthesis paragraph (can be added later via rka_review_cluster)
        confidence: strong, moderate, emerging, contested, refuted
        claim_ids: Optional list of claim IDs to assign as members
    """
    payload = {
        "label": label,
        "confidence": confidence,
    }
    if research_question_id:
        payload["research_question_id"] = research_question_id
    if synthesis:
        payload["synthesis"] = synthesis

    async with _client(project_id) as c:
        r = await c.post("/api/clusters", json=payload)
        _raise_with_detail(r)
        cluster = r.json()
        cluster_id = cluster["id"]
        _record_entity("cluster", cluster_id, f"Cluster: {label[:60]}")

        assigned = 0
        if claim_ids:
            outcomes = await _assign_cluster_claims(c, cluster_id, claim_ids)
            _raise_cluster_write_failure(cluster_id, outcomes, cluster_created=True)
            assigned = len(outcomes)

            # The edge service owns claim_count. Mark synthesis only after all
            # requested memberships have acknowledged success.
            update_error = None
            try:
                response = await c.put(
                    f"/api/clusters/{cluster_id}",
                    json={
                        "needs_reprocessing": False,
                        "synthesized_by": "brain",
                    },
                )
                if not response.is_success:
                    update_error = {
                        "stage": "cluster_update",
                        "status_code": response.status_code,
                        "outcome": "unknown" if response.is_server_error else "rejected",
                    }
            except httpx.RequestError as exc:
                update_error = {
                    "stage": "cluster_update",
                    "status_code": None,
                    "outcome": "unknown",
                    "error": type(exc).__name__,
                }
            _raise_cluster_write_failure(
                cluster_id,
                outcomes,
                cluster_created=True,
                update_error=update_error,
            )

    parts = [f"Created cluster {cluster_id} ({label}), confidence={confidence}"]
    if assigned:
        parts.append(f"{assigned} claims assigned")
    if research_question_id:
        parts.append(f"linked to RQ {research_question_id}")
    return ", ".join(parts)


@tool(category="claims")
async def rka_assign_claims_to_cluster(
    cluster_id: str,
    claim_ids: list[str],
    *,
    project_id: str,
) -> str:
    """Brain assigns existing claims to an existing evidence cluster.

    Creates member_of edges between claims and the cluster.

    Args:
        cluster_id: Target evidence cluster ID
        claim_ids: List of claim IDs to assign
    """
    async with _client(project_id) as c:
        outcomes = await _assign_cluster_claims(c, cluster_id, claim_ids)
    _raise_cluster_write_failure(cluster_id, outcomes)
    results = [f"  {item['claim_id']}: assigned" for item in outcomes]
    return (
        f"Assigned {len(outcomes)}/{len(claim_ids)} claims to cluster {cluster_id}:\n"
        + "\n".join(results)
    )
