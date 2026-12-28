"""Review-queue and contradiction-resolution handlers.

Internal handlers reached through the typed ``rka_query`` / ``rka_execute``
dispatch; moved verbatim out of ``rka/mcp/server.py`` (#182).
``rka.mcp.server`` re-exports every name defined here.
"""

from __future__ import annotations

import httpx
import json

from rka.mcp._enums import (
    EvidenceStatusLit,
)
from rka.mcp.core import (
    _client,
    _raise_with_detail,
    tool,
)
from rka.mcp.handlers.claims import (
    _attempt_writes,
    _raise_incomplete_write,
)


@tool(category="claims")
async def rka_get_review_queue(
    status: str = "pending",
    limit: int = 20,
    *,
    project_id: str,
    target_type: str | None = None,
    flag: str | None = None,
) -> str:
    """Get items in the Brain review queue.

    The review queue contains items that need Brain-level attention:
    low-confidence clusters, potential contradictions, complex syntheses,
    re-distillation reviews, cross-topic links, and stale themes.

    Args:
        status: pending, acknowledged, resolved, dismissed, reviewed (non-pending), or all
        target_type: Stored item type
        flag: Review reason
        limit: Max results
    """
    async with _client(project_id) as c:
        params = {"status": status, "limit": limit, "target_type": target_type, "flag": flag}
        r = await c.get(
            "/api/review-queue", params={k: v for k, v in params.items() if v is not None}
        )
        _raise_with_detail(r)
    items = r.json()
    if not items:
        return "No review items." if status == "all" else f"No {status} review items."
    lines = [f"Review queue ({len(items)} items, filter={status}):"]
    for item in items:
        lines.append(
            f"  [{item['id']}] status={item['status']} {item['flag']} — {item['item_type']}:{item['item_id']}"
        )
        if item.get("context"):
            ctx = (
                item["context"] if isinstance(item["context"], str) else json.dumps(item["context"])
            )
            lines.append(f"    Context: {ctx[:500]}")
        lines.append(
            f"    Priority: {item.get('priority', '?')} | Raised by: {item.get('raised_by', '?')}"
        )
    return "\n".join(lines)


@tool(category="claims")
async def rka_review_cluster(
    cluster_id: str,
    confidence: str,
    synthesis: str,
    gaps: list[str] | None = None,
    contradictions: list[str] | None = None,
    resolve_queue_items: list[str] | None = None,
    research_question_id: str | None = None,
    *,
    project_id: str,
) -> str:
    """Brain reviews and enriches an evidence cluster.

    The Brain evaluates a cluster's evidence and writes back a definitive
    synthesis with proper confidence assessment. This replaces the local LLM's synthesis.

    Args:
        cluster_id: Evidence cluster to review
        confidence: Brain's assessed confidence (strong, moderate, emerging, contested, refuted)
        synthesis: Brain's written synthesis paragraph
        gaps: Brain-identified evidence gaps
        contradictions: Brain-confirmed contradictions
        resolve_queue_items: Review queue item IDs to mark as resolved
        research_question_id: Decision ID (kind=research_question) to assign this cluster to
    """
    # Update cluster
    payload = {
        "synthesis": synthesis,
        "confidence": confidence,
        "synthesized_by": "brain",
        "needs_reprocessing": False,
        "research_question_id": research_question_id,
    }
    body = {k: v for k, v in payload.items() if v is not None}
    async with _client(project_id) as c:
        r = await c.put(f"/api/clusters/{cluster_id}", json=body)
        _raise_with_detail(r)

        # Resolve review queue items. The cluster update above is already
        # committed, so a failure here is reported, not hidden.
        outcomes = await _attempt_writes(
            [
                (
                    {"stage": "review_item_resolution", "review_item_id": item_id},
                    lambda item_id=item_id: c.put(
                        f"/api/review-queue/{item_id}",
                        json={
                            "status": "resolved",
                            "resolved_by": "brain",
                            "resolution": f"Cluster {cluster_id} reviewed: {confidence}",
                        },
                    ),
                )
                for item_id in (resolve_queue_items or [])
            ]
        )
    _raise_incomplete_write(
        "cluster_review_incomplete",
        outcomes,
        cluster_id=cluster_id,
        cluster_updated=True,
        resolved_review_item_ids=[
            item["review_item_id"] for item in outcomes if item["outcome"] == "applied"
        ],
    )

    parts = [f"Cluster {cluster_id} updated: confidence={confidence}, synthesized_by=brain"]
    if research_question_id:
        parts.append(f"assigned to RQ {research_question_id}")
    return ", ".join(parts)


@tool(category="claims")
async def rka_review_claims(
    claim_ids: list[str],
    action: str = "approve",
    confidence_override: float | None = None,
    evidence_status: EvidenceStatusLit | None = None,
    *,
    project_id: str,
) -> str:
    """Brain reviews claim grounding and explicit evidence assessments.

    Args:
        claim_ids: List of claim IDs to review
        action: approve (mark source-grounded), reject (mark stale and ungrounded),
            adjust (set numeric confidence and/or evidence_status)
        confidence_override: New confidence value (0.0-1.0), used with action=adjust
        evidence_status: Explicit scientific evidence assessment. This is never
            inferred from approve/reject and is independent from verified.
    """
    # Reject an unusable request before the first write, not per claim.
    if action == "approve":
        payload: dict = {"verified": True}
    elif action == "reject":
        payload = {"stale": True, "verified": False}
    elif action == "adjust":
        if confidence_override is None and evidence_status is None:
            raise ValueError(
                "rka_execute(operation='review_claims'): action='adjust' requires confidence_override "
                "and/or evidence_status"
            )
        payload = {}
        if confidence_override is not None:
            payload["confidence"] = confidence_override
    else:
        raise ValueError(
            f"rka_execute(operation='review_claims'): unknown action {action!r}; use approve, reject or adjust"
        )
    if evidence_status is not None:
        payload["evidence_status"] = evidence_status

    async with _client(project_id) as c:
        outcomes = await _attempt_writes(
            [
                (
                    {"stage": "claim_review", "claim_id": cid},
                    lambda cid=cid: c.put(f"/api/claims/{cid}", json=payload),
                )
                for cid in claim_ids
            ]
        )
    _raise_incomplete_write(
        "claim_review_incomplete",
        outcomes,
        action=action,
        reviewed_claim_ids=[item["claim_id"] for item in outcomes if item["outcome"] == "applied"],
    )
    return "\n".join(f"{cid}: {action}d" for cid in claim_ids)


_REVIEW_QUEUE_PAGE = 100
_CLAIM_ACTION_RESULT = {
    "reject": "marked stale",
    "keep": "kept",
    "reframe": "flagged for re-extraction",
}


def _normalize_claim_actions(
    claim_actions: list[dict[str, str]] | dict[str, str] | None,
) -> list[tuple[str, str]]:
    """Validate every action before the first write; never skip one silently."""
    if not claim_actions:
        return []
    if isinstance(claim_actions, dict):
        pairs = list(claim_actions.items())
    else:
        pairs = []
        for entry in claim_actions:
            if not isinstance(entry, dict) or set(entry) != {"id", "action"}:
                raise ValueError(
                    "rka_execute(operation='resolve_contradiction'): each claim_actions entry must be "
                    '{"id": "clm_...", "action": "reject" | "keep" | "reframe"}'
                )
            pairs.append((entry["id"], entry["action"]))
    for claim_id, action in pairs:
        if not isinstance(claim_id, str) or not claim_id.strip():
            raise ValueError(
                "rka_execute(operation='resolve_contradiction'): claim_actions id must be a claim ID"
            )
        if action not in _CLAIM_ACTION_RESULT:
            raise ValueError(
                f"rka_execute(operation='resolve_contradiction'): unknown action {action!r} for {claim_id}; "
                "use reject, keep or reframe"
            )
    return pairs


@tool(category="claims")
async def rka_resolve_contradiction(
    cluster_id: str,
    resolution: str,
    claim_actions: list[dict[str, str]] | dict[str, str] | None = None,
    *,
    project_id: str,
) -> str:
    """Brain resolves a flagged contradiction within an evidence cluster.

    Args:
        cluster_id: The cluster containing the contradiction
        resolution: Brain's explanation of how the contradiction is resolved
        claim_actions: Optional list of ``{"id": claim_id, "action": ...}``.
            ``reject`` marks the claim stale; ``keep`` and ``reframe`` are
            recorded in the result and write nothing. The pre-typed mapping
            ``{claim_id: action}`` is still accepted from legacy callers.
    """
    actions = _normalize_claim_actions(claim_actions)
    lines = [f"Resolving contradiction in cluster {cluster_id}"]
    outcomes: list[dict] = []
    async with _client(project_id) as c:
        outcomes += await _attempt_writes(
            [
                (
                    {"stage": "claim_action", "claim_id": cid, "action": action},
                    lambda cid=cid: c.put(f"/api/claims/{cid}", json={"stale": True}),
                )
                for cid, action in actions
                if action == "reject"
            ]
        )
        # Closing a review item cannot be undone. Do it only when every
        # requested claim action was acknowledged; otherwise leave the flag
        # pending so the contradiction is still visible for the retry.
        claim_actions_failed = any(item["outcome"] != "applied" for item in outcomes)

        # Find every pending contradiction flag on this cluster. The list is
        # paginated, so one default page is not evidence that none exists.
        matching: list[str] = []
        offset = 0
        while not claim_actions_failed:
            try:
                page = await c.get(
                    "/api/review-queue",
                    params={
                        "status": "pending",
                        "flag": "potential_contradiction",
                        "limit": _REVIEW_QUEUE_PAGE,
                        "offset": offset,
                    },
                )
            except httpx.RequestError as exc:
                outcomes.append(
                    {
                        "stage": "review_queue_lookup",
                        "outcome": "unknown",
                        "status_code": None,
                        "error": type(exc).__name__,
                    }
                )
                break
            if not page.is_success:
                outcomes.append(
                    {
                        "stage": "review_queue_lookup",
                        "status_code": page.status_code,
                        "outcome": "unknown" if page.is_server_error else "rejected",
                    }
                )
                break
            items = page.json()
            matching += [item["id"] for item in items if item.get("item_id") == cluster_id]
            if len(items) < _REVIEW_QUEUE_PAGE:
                break
            offset += _REVIEW_QUEUE_PAGE

        outcomes += await _attempt_writes(
            [
                (
                    {"stage": "review_item_resolution", "review_item_id": item_id},
                    lambda item_id=item_id: c.put(
                        f"/api/review-queue/{item_id}",
                        json={
                            "status": "resolved",
                            "resolved_by": "brain",
                            "resolution": resolution,
                        },
                    ),
                )
                for item_id in matching
            ]
        )

    _raise_incomplete_write(
        "contradiction_resolution_incomplete",
        outcomes,
        cluster_id=cluster_id,
        stale_claim_ids=[
            item["claim_id"]
            for item in outcomes
            if item["stage"] == "claim_action" and item["outcome"] == "applied"
        ],
        resolved_review_item_ids=[
            item["review_item_id"]
            for item in outcomes
            if item["stage"] == "review_item_resolution" and item["outcome"] == "applied"
        ],
    )
    for cid, action in actions:
        lines.append(f"  {cid}: {_CLAIM_ACTION_RESULT[action]}")
    lines += [f"  Resolved review item {item_id}" for item_id in matching]
    lines.append(f"  Resolution: {resolution}")
    return "\n".join(lines)
