"""Knowledge-freshness handlers (supersession, staleness, contradictions).

Internal handlers reached through the typed ``rka_query`` / ``rka_execute``
dispatch; moved verbatim out of ``rka/mcp/server.py`` (#182).
``rka.mcp.server`` re-exports every name defined here.
"""

from __future__ import annotations

from rka.mcp.core import (
    _client,
    _raise_with_detail,
    tool,
)


def handover_warning(info: dict) -> str:
    """Describe a timestamp difference without asserting that a rule is obsolete."""
    targets = []
    if info.get("status_updated_at"):
        targets.append("project status")
    pins = info.get("earlier_pinned_ids") or []
    if pins:
        suffix = " …" if len(pins) > 5 or info.get("more_pins") else ""
        targets.append("pinned notes " + ", ".join(pins[:5]) + suffix)
    return (
        f"Review {' and '.join(targets)} against newer activity "
        f"{info['latest_activity_id']} ({info['latest_activity_at']}). "
        "The dates alone do not establish a conflict."
    )


# ============================================================
# Knowledge freshness tools
# ============================================================


@tool(category="decision")
async def rka_orphan_supersedes(*, project_id: str) -> str:
    """List decisions marked superseded that have no pointer to a replacement.

    A decision reading `superseded` with an empty `superseded_by` tells a
    reader it is dead but not what replaced it — the shape that sends a
    session hunting for a successor it cannot reach. Pair with
    `rka_link_supersession` to reconnect one.
    """
    async with _client(project_id) as c:
        r = await c.get("/api/decisions/orphan-supersedes")
        _raise_with_detail(r)
        rows = r.json()
    if not rows:
        return "No orphaned supersede chains in this project."
    lines = [f"{len(rows)} orphaned supersede chain(s):"]
    for row in rows:
        lines.append(f"  {row['id']}  [{(row.get('updated_at') or '')[:10]}]")
        lines.append(f"     {(row.get('question') or '')[:110]}")
        if row.get("chosen"):
            lines.append(f"     chose: {row['chosen'][:100]}")
    lines.append(
        "\nEach needs a human to name its replacement — the record carries no "
        "automatic pointer. Then call rka_execute(operation='link_supersession')."
    )
    return "\n".join(lines)


@tool(category="decision")
async def rka_link_supersession(
    old_decision_id: str,
    new_decision_id: str,
    apply: bool = False,
    actor: str = "pi",
    *,
    project_id: str,
) -> str:
    """Reconnect two EXISTING decisions as superseded -> replacement.

    Distinct from `rka_supersede_decision`, which *creates* the replacement.
    Use this when both rows already exist and only the chain between them is
    missing. Replays the full supersede sequence without creating anything:
    scope-version bump, the superseded_by pointer, the `supersedes`
    entity_link, the staleness cascade over claims and clusters sourced from
    the old decision's journal entries, a re-distill review row, and the
    decision_superseded event. Idempotent — satisfied steps report ALREADY.

    Args:
        old_decision_id: the superseded decision missing its pointer
        new_decision_id: the existing decision that replaced it
        apply: False (default) previews the steps; True performs them. A
            wrong pointer is worse than a missing one, so preview first.
        actor: recorded on the backfilled rows (pi | brain | executor | system)
    """
    async with _client(project_id) as c:
        r = await c.post(
            "/api/decisions/link-supersession",
            json={
                "old_decision_id": old_decision_id,
                "new_decision_id": new_decision_id,
                "apply": apply,
                "actor": actor,
            },
        )
        _raise_with_detail(r)
        data = r.json()
    head = (
        "APPLIED"
        if data.get("applied")
        else ("DRY RUN — nothing written" if data.get("dry_run") else "NO-OP")
    )
    lines = [f"{head}: {old_decision_id} -> {new_decision_id}"]
    for step in data.get("steps", []):
        mark = {"DONE": "+", "ALREADY": "=", "WOULD": ".", "SKIPPED": "-"}.get(step["state"], "?")
        lines.append(
            f"  [{mark}] {step['step']}: {step['state']}  {step.get('detail') or ''}".rstrip()
        )
    if data.get("dry_run"):
        lines.append("\nRe-call with apply=True to perform these steps.")
    return "\n".join(lines)


@tool(category="maintenance")
async def rka_flag_stale(
    entity_id: str,
    reason: str,
    staleness: str = "yellow",
    propagate: bool = True,
    *,
    project_id: str,
) -> str:
    """Flag a claim, cluster, or decision as potentially stale.

    When propagate=true, traverses dependency graph: stale claim → flag parent
    cluster (if >50% claims stale) → flag decisions citing the cluster.

    Args:
        entity_id: The entity to flag (clm_..., ecl_..., or dec_...)
        reason: Why this entity is stale (e.g., "Contradicted by newer experiment in jrn_01...")
        staleness: yellow (aging/partially conflicting) or red (directly contradicted)
        propagate: If true, traverse dependency graph and flag dependent entities
    """
    async with _client(project_id) as c:
        r = await c.post(
            "/api/freshness/flag-stale",
            json={
                "entity_id": entity_id,
                "reason": reason,
                "staleness": staleness,
                "propagate": propagate,
            },
        )
        _raise_with_detail(r)
        data = r.json()

    flagged = data.get("flagged", [])
    lines = [f"Flagged {len(flagged)} entities:"]
    for f in flagged:
        icon = "🔴" if f.get("staleness") == "red" else "🟡"
        lines.append(f"  {icon} {f['id']} → {f.get('staleness', 'yellow')}")
    return "\n".join(lines)


@tool(category="maintenance")
async def rka_check_freshness(
    days_threshold: int = 30,
    *,
    project_id: str,
) -> str:
    """Scan for potentially stale knowledge items.

    Pure SQL scan — no LLM needed. Returns items that may need Brain review:
    claims already flagged, claims with superseded sources, aging claims,
    and stale clusters.

    Args:
        days_threshold: Claims older than this may need freshness review (default 30)
    """
    async with _client(project_id) as c:
        r = await c.get("/api/freshness/check", params={"days_threshold": days_threshold})
        _raise_with_detail(r)
        data = r.json()

    total = data.get("total_items", 0)
    lines = [
        f"## Knowledge Freshness: {total} items need review\n"
        if total
        else "No claim or cluster freshness flags in this scan."
    ]
    if data.get("handover_review"):
        lines.append(handover_warning(data["handover_review"]))
    for key, cat in data.get("categories", {}).items():
        if cat["count"] == 0:
            continue
        lines.append(f"### {cat['description']} ({cat['count']})")
        shown = cat["ids"][:10]
        lines.append(f"  IDs: {', '.join(shown)}")
        if len(cat["ids"]) > 10:
            lines.append(f"  ... and {len(cat['ids']) - 10} more")
        lines.append(f"  Fix: {cat['fix_action']}")
        lines.append("")
    return "\n".join(lines)


@tool(category="core")
async def rka_resolve_stale(
    entity_id: str,
    verdict: str,
    resolution: str,
    resolved_by: str,
    journal_id: str | None = None,
    *,
    project_id: str,
) -> dict:
    """Record a reasoned stale disposition; does not revive structural invalidity."""
    async with _client(project_id=project_id) as c:
        response = await c.post(
            "/api/freshness/resolve-stale",
            json={
                "entity_id": entity_id,
                "verdict": verdict,
                "resolution": resolution,
                "resolved_by": resolved_by,
                "journal_id": journal_id,
            },
        )
        _raise_with_detail(response)
        return response.json()


@tool(category="core")
async def rka_record_directive_dependency(
    directive_id: str, decision_id: str, declared_by: str, reason: str, *, project_id: str
) -> dict:
    """Explicitly declare that a directive requires a current decision."""
    async with _client(project_id) as c:
        response = await c.post(
            f"/api/notes/{directive_id}/dependencies",
            json={"decision_id": decision_id, "declared_by": declared_by, "reason": reason},
        )
        _raise_with_detail(response)
        return response.json()


@tool(category="maintenance")
async def rka_detect_contradictions(
    entity_id: str,
    similarity_threshold: float = 0.7,
    max_results: int = 5,
    *,
    project_id: str,
) -> str:
    """Find claims that may contradict a given claim or journal entry.

    Uses vector similarity (or FTS fallback) to find semantically related claims,
    then surfaces them for Brain review. Does NOT auto-resolve — the Brain
    decides whether conflicts are real contradictions.

    Args:
        entity_id: A claim (clm_...) or journal entry (jrn_...) to check against
        similarity_threshold: Minimum similarity to consider (default 0.7)
        max_results: Maximum candidates to return (default 5)
    """
    async with _client(project_id) as c:
        r = await c.post(
            "/api/freshness/detect-contradictions",
            json={
                "entity_id": entity_id,
                "similarity_threshold": similarity_threshold,
                "max_results": max_results,
            },
        )
        _raise_with_detail(r)
        data = r.json()

    candidates = data.get("candidates", [])
    if not candidates:
        return data.get("message", f"No similar claims found for {entity_id}.")

    lines = [f"Contradiction check for {entity_id}:"]
    for c in candidates:
        sim = c.get("similarity", 0)
        icon = "⚠️" if sim >= 0.8 else "ℹ️"
        cluster_str = f" (cluster: {c['cluster_id']})" if c.get("cluster_id") else ""
        lines.append(
            f'  {icon} {sim:.2f} — {c["claim_id"]} [{c["claim_type"]}] "{c["content"]}"{cluster_str}'
        )
    lines.append(
        "Brain: review these candidates and use rka_execute(operation='flag_stale') if any are genuine contradictions."
    )
    return "\n".join(lines)
