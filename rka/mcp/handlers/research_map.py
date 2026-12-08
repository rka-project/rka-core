"""Research-map handlers: clusters, claims, claim scope, interpretation reads.

Internal handlers reached through the typed ``rka_query`` / ``rka_execute``
dispatch; moved verbatim out of ``rka/mcp/server.py`` (#182).
``rka.mcp.server`` re-exports every name defined here.
"""

from __future__ import annotations

import json

from rka.mcp._enums import (
    EvidenceStatusLit,
)
from rka.mcp.core import (
    _client,
    _raise_with_detail,
    _strip_none,
    tool,
)
from rka.mcp.handlers.retrieval import (
    _currency_marker,
)


# ============================================================
# v2.0: Research Map, Claims, Provenance, Review Queue
# ============================================================


@tool(category="claims")
async def rka_list_clusters(
    research_question_id: str | None = None,
    confidence: str | None = None,
    limit: int = 50,
    *,
    project_id: str,
) -> str:
    """List evidence clusters with claim counts.

    Returns cluster ID, label, confidence, claim count, research question,
    and truncated synthesis for each cluster.

    Args:
        research_question_id: Filter to clusters under a specific RQ (dec_... ID)
        confidence: Filter by confidence level: strong, moderate, emerging, contested, refuted
        limit: Max results (default 50)
    """
    params: dict = {"limit": limit}
    if research_question_id:
        params["research_question_id"] = research_question_id
    if confidence:
        params["confidence"] = confidence
    async with _client(project_id) as c:
        r = await c.get("/api/clusters", params=params)
        _raise_with_detail(r)
    clusters = r.json()
    if not clusters:
        return "No clusters found matching filters."
    lines = [f"Found {len(clusters)} clusters:"]
    for cl in clusters:
        conf = cl.get("confidence", "emerging")
        rq = cl.get("research_question_id") or "unassigned"
        lines.append(
            f"  [{conf}] {cl['id']} — {cl['label']} "
            f"({cl.get('claim_count', 0)} claims){_currency_marker(cl)}"
        )
        lines.append(f"    RQ: {rq}")
        synthesis = cl.get("synthesis") or ""
        if synthesis:
            lines.append(f"    {synthesis[:100]}{'…' if len(synthesis) > 100 else ''}")
    return "\n".join(lines)


@tool(category="claims")
async def rka_get_research_map(*, project_id: str) -> str:
    """Get the three-level research map: Research Questions → Evidence Clusters → Claims.

    Returns a structured overview of all research questions with cluster counts,
    confidence indicators, gap counts, and contradiction flags.
    """
    async with _client(project_id) as c:
        r = await c.get("/api/research-map")
        _raise_with_detail(r)
    data = r.json()
    lines = []
    summary = data.get("summary", {})
    lines.append(
        f"Research Map: {summary.get('total_rqs', 0)} RQs, "
        f"{summary.get('total_clusters', 0)} clusters, "
        f"{summary.get('total_claims', 0)} claims"
    )
    lines.append(
        f"Gaps: {summary.get('total_gaps', 0)} | "
        f"Contradictions: {summary.get('total_contradictions', 0)} | "
        f"Pending review: {summary.get('pending_review', 0)}"
    )
    lines.append("")
    for rq in data.get("research_questions", []):
        rq_status_icons = {
            "open": "●",
            "active": "●",
            "partially_answered": "◐",
            "answered": "✓",
            "reframed": "↻",
            "closed": "○",
        }
        status_icon = rq_status_icons.get(rq.get("status", ""), "●")
        total_claims = rq.get("total_claims", 0)
        cluster_count = rq.get("cluster_count", 0)
        lines.append(f"{status_icon} [{rq['id']}] {rq['question']}")
        lines.append(
            f"  {cluster_count} clusters, {total_claims} claims, "
            f"{rq.get('gap_count', 0)} gaps, "
            f"{rq.get('contradiction_count', 0)} contradictions"
        )
        clusters = rq.get("clusters", [])
        max_shown = 10
        for i, cl in enumerate(clusters[:max_shown]):
            connector = (
                "└─" if i == len(clusters[:max_shown]) - 1 and len(clusters) <= max_shown else "├─"
            )
            staleness_icon = {"green": "🟢", "yellow": "🟡", "red": "🔴"}.get(
                cl.get("staleness", "green"), "🟢"
            )
            lines.append(
                f"  {connector} [{cl.get('confidence', '?')}, {staleness_icon}] {cl['label']} "
                f"({cl.get('claim_count', 0)} claims) — {cl['id']}{_currency_marker(cl)}"
            )
        if len(clusters) > max_shown:
            lines.append(f"  └─ ... ({len(clusters) - max_shown} more)")
    unassigned = data.get("unassigned_clusters", [])
    if unassigned:
        lines.append(f"\nUnassigned clusters: {len(unassigned)}")
        for uc in unassigned[:5]:
            lines.append(
                f"  - [{uc.get('confidence', '?')}] {uc['label']} "
                f"({uc.get('claim_count', 0)} claims) — {uc['id']}{_currency_marker(uc)}"
            )
        if len(unassigned) > 5:
            lines.append(f"  ... ({len(unassigned) - 5} more)")
    return "\n".join(lines)


@tool(category="claims")
async def rka_get_claims(
    source_entry_id: str | None = None,
    cluster_id: str | None = None,
    claim_type: str | None = None,
    verified: bool | None = None,
    evidence_status: EvidenceStatusLit | None = None,
    stale: bool | None = None,
    limit: int = 20,
    *,
    project_id: str,
) -> str:
    """Query claims with filters.

    Claim content is truncated in listings. Use rka_get(id) to read the full claim.

    Args:
        source_entry_id: Filter by source journal entry ID
        cluster_id: Filter by evidence cluster ID
        claim_type: Filter by type: hypothesis, evidence, method, result, observation, assumption
        verified: Filter by source-grounding/extraction-fidelity status
        evidence_status: Filter by independent scientific evidence assessment
        stale: Filter by stale status (true = needs re-distillation)
        limit: Max results (default 20)
    """
    params = {"limit": limit}
    if source_entry_id:
        params["source_entry_id"] = source_entry_id
    if cluster_id:
        params["cluster_id"] = cluster_id
    if claim_type:
        params["claim_type"] = claim_type
    if verified is not None:
        params["verified"] = verified
    if evidence_status is not None:
        params["evidence_status"] = evidence_status
    if stale is not None:
        params["stale"] = stale
    async with _client(project_id) as c:
        r = await c.get("/api/claims", params=params)
        _raise_with_detail(r)
    claims = r.json()
    if not claims:
        return "No claims found matching filters."
    lines = [f"Found {len(claims)} claims:"]
    for cl in claims:
        v = "✓" if cl.get("verified") else "○"
        evidence = cl.get("evidence_status", "unassessed")
        contradiction_state = cl.get("contradicted")
        contradicted = (
            "yes"
            if contradiction_state is True
            else "no"
            if contradiction_state is False
            else "unknown"
        )
        s = " [STALE]" if cl.get("stale") else _currency_marker(cl)
        lines.append(
            f"  [{cl['id']}] ({cl['claim_type']}) "
            f"grounded={v} evidence={evidence} contradicted={contradicted} "
            f"scope={cl.get('scope_readiness', 'missing')} "
            f"scope_rev={cl.get('scope_revision', 0)} "
            f"conf={cl.get('confidence', '?'):.2f}{s}"
        )
        lines.append(f"    {cl['content'][:500]}")
        lines.append(f"    source: {cl['source_entry_id']}")
    return "\n".join(lines)


@tool(category="claims")
async def rka_get_claim_scope(claim_id: str, *, project_id: str) -> str:
    """Fetch current claim-scope readiness plus immutable scope history."""
    async with _client(project_id) as c:
        r = await c.get(f"/api/claims/{claim_id}/scope")
        _raise_with_detail(r)
    return json.dumps(r.json(), indent=2, ensure_ascii=False)


@tool(category="claims")
async def rka_set_claim_scope(
    claim_id: str,
    expected_revision: int,
    actor: str,
    reason: str,
    conditions: list[dict] | None = None,
    uncertainty: str = "unknown",
    uncertainty_note: str | None = None,
    extension_policy: str | None = None,
    allowed_extensions: list[str] | None = None,
    prohibited_extensions: list[str] | None = None,
    falsifier_status: str = "unknown",
    falsifier: str | None = None,
    falsifier_rationale: str | None = None,
    disconfirming_claim_ids: list[str] | None = None,
    review_status: str = "draft",
    *,
    project_id: str,
) -> str:
    """Append a revision-guarded canonical claim-scope contract."""
    payload = {
        "expected_revision": expected_revision,
        "actor": actor,
        "reason": reason,
        "conditions": conditions or [],
        "uncertainty": uncertainty,
        "uncertainty_note": uncertainty_note,
        "extension_policy": extension_policy,
        "allowed_extensions": allowed_extensions or [],
        "prohibited_extensions": prohibited_extensions or [],
        "falsifier_status": falsifier_status,
        "falsifier": falsifier,
        "falsifier_rationale": falsifier_rationale,
        "disconfirming_claim_ids": disconfirming_claim_ids or [],
        "review_status": review_status,
    }
    async with _client(project_id) as c:
        r = await c.post(f"/api/claims/{claim_id}/scope", json=payload)
        _raise_with_detail(r)
    return json.dumps(r.json(), indent=2, ensure_ascii=False)


@tool(category="claims")
async def rka_get_interpretation_candidates(
    candidate_id: str | None = None,
    review_status: str | None = None,
    disposition: str | None = None,
    epistemic_kind: str | None = None,
    source_type: str | None = None,
    source_id: str | None = None,
    limit: int = 50,
    *,
    project_id: str,
) -> str:
    """List staged interpretations or fetch one detailed candidate."""
    async with _client(project_id) as c:
        if candidate_id:
            response = await c.get(f"/api/interpretations/{candidate_id}")
        else:
            response = await c.get(
                "/api/interpretations",
                params=_strip_none(
                    {
                        "review_status": review_status,
                        "disposition": disposition,
                        "epistemic_kind": epistemic_kind,
                        "source_type": source_type,
                        "source_id": source_id,
                        "limit": limit,
                    }
                ),
            )
        _raise_with_detail(response)
    return json.dumps(response.json(), indent=2)
