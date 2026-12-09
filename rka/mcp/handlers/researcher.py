"""Researcher-experience handlers (changelog, evidence, paper processing).

Internal handlers reached through the typed ``rka_query`` / ``rka_execute``
dispatch; moved verbatim out of ``rka/mcp/server.py`` (#182).
``rka.mcp.server`` re-exports every name defined here.
"""

from __future__ import annotations

from rka.mcp.core import (
    _client,
    _raise_with_detail,
    _record_entity,
    tool,
)


# ============================================================
# Researcher experience tools
# ============================================================


@tool(category="session")
async def rka_get_changelog(
    since: str,
    limit: int = 50,
    *,
    project_id: str,
) -> str:
    """Show what changed since a given date across all entity types.

    Returns created and modified entities (journal, decisions, literature,
    claims, clusters, missions) grouped by action, with a statistics block.

    Args:
        since: ISO date/datetime (e.g. "2026-04-10" or "2026-04-10T14:00:00Z")
        limit: Max results per category (default 50)
    """
    async with _client(project_id) as c:
        r = await c.get("/api/changelog", params={"since": since, "limit": limit})
        _raise_with_detail(r)
        data = r.json()

    stats = data.get("statistics", {})
    created = data.get("created", [])
    modified = data.get("modified", [])

    lines = [f"## Changelog since {since}"]
    lines.append(
        f"Created: {stats.get('total_created', 0)} | Modified: {stats.get('total_modified', 0)}"
    )
    by_type = stats.get("by_type", {})
    if by_type:
        lines.append("By type: " + ", ".join(f"{k}: {v}" for k, v in by_type.items()))
    lines.append("")

    if created:
        lines.append("### Created")
        for e in created:
            lines.append(f"  [{e['entity_type']}] {e['id']}: {e.get('label', '')}")
        lines.append("")

    if modified:
        lines.append("### Modified")
        for e in modified:
            lines.append(f"  [{e['entity_type']}] {e['id']}: {e.get('label', '')}")

    if not created and not modified:
        lines.append("No changes since " + since)

    return "\n".join(lines)


@tool(category="claims")
async def rka_assemble_evidence(
    research_question_id: str,
    format: str = "progress_report",
    *,
    project_id: str,
) -> str:
    """Assemble evidence under a research question into a structured markdown draft.

    Pulls cluster syntheses, key claims, decision rationale, and cited literature
    into a document the Brain can edit and refine. No LLM needed — structured
    concatenation of existing data.

    Args:
        research_question_id: The RQ decision ID (dec_...)
        format: lit_review | progress_report | proposal_section
    """
    async with _client(project_id) as c:
        r = await c.get(
            "/api/assemble-evidence",
            params={
                "research_question_id": research_question_id,
                "format": format,
            },
        )
        _raise_with_detail(r)
        data = r.json()

    return data["content"]


@tool(category="claims")
async def rka_split_cluster(
    source_id: str,
    new_clusters: list[dict],
    *,
    project_id: str,
) -> str:
    """Split a cluster into multiple new clusters by reassigning its claims.

    Claims not mentioned in any new_cluster stay in the source.
    Claim-to-entry provenance links are preserved — only cluster membership changes.

    Args:
        source_id: Cluster to split (ecl_...)
        new_clusters: List of {label: str, claim_ids: [str], research_question_id?: str}
    """
    async with _client(project_id) as c:
        r = await c.post(
            "/api/clusters/split",
            json={
                "source_id": source_id,
                "new_clusters": new_clusters,
            },
        )
        _raise_with_detail(r)
        data = r.json()

    lines = [f"Split {source_id} → {len(data['new_clusters'])} new clusters:"]
    for nc in data["new_clusters"]:
        lines.append(f"  {nc['id']}: {nc['label']} ({nc['claim_count']} claims)")
        _record_entity("cluster", nc["id"], nc["label"])
    lines.append(f"Source retains {data['source_remaining_claims']} claims")
    return "\n".join(lines)


@tool(category="claims")
async def rka_merge_clusters(
    source_ids: list[str],
    target_label: str,
    target_synthesis: str | None = None,
    research_question_id: str | None = None,
    *,
    project_id: str,
) -> str:
    """Merge multiple clusters into one new cluster.

    All claims from source clusters are reassigned to the new cluster.
    Source clusters are left empty. Claim-to-entry provenance links are preserved.

    Args:
        source_ids: Clusters to merge (list of ecl_...)
        target_label: Label for the new combined cluster
        target_synthesis: Brain's synthesis for the merged cluster
        research_question_id: RQ to assign the new cluster to
    """
    async with _client(project_id) as c:
        r = await c.post(
            "/api/clusters/merge",
            json={
                "source_ids": source_ids,
                "target_label": target_label,
                "target_synthesis": target_synthesis,
                "research_question_id": research_question_id,
            },
        )
        _raise_with_detail(r)
        data = r.json()

    _record_entity("cluster", data["target_id"], target_label)
    lines = [
        f"Merged {len(source_ids)} clusters into {data['target_id']}: {target_label}",
        f"  {data['total_claims_moved']} claims moved",
        f"  Sources left empty: {', '.join(source_ids)}",
    ]
    return "\n".join(lines)


@tool(category="literature")
async def rka_process_paper(
    lit_id: str,
    annotations: list[dict],
    summary: str | None = None,
    *,
    project_id: str,
) -> str:
    """Process reading annotations from a paper into structured claims.

    Creates a journal entry with reading notes, then extracts claims from
    each annotation. Optionally assigns claims to clusters inline.
    Auto-advances literature status from to_read to reading.

    Args:
        lit_id: Literature entry ID (lit_...)
        annotations: List of reading annotations:
            - passage: Key text/finding from the paper
            - note: Your interpretation or commentary (optional)
            - claim_type: hypothesis | evidence | method | result | observation | assumption
            - confidence: 0.0-1.0 (default 0.5)
            - cluster_id: Optional cluster to assign to (ecl_...)
        summary: Overall paper summary (becomes the journal entry content)
    """
    async with _client(project_id) as c:
        r = await c.post(
            "/api/literature/process-paper",
            json={
                "lit_id": lit_id,
                "annotations": annotations,
                "summary": summary,
            },
        )
        _raise_with_detail(r)
        data = r.json()

    _record_entity("journal", data["journal_entry_id"], f"Reading notes for {lit_id}")
    for cl in data.get("claims", []):
        _record_entity("claim", cl["id"], f"{cl['claim_type']}: {cl['content']}")

    lines = [
        f"Processed {len(data['claims'])} annotations from {lit_id}:",
        f"  Journal entry: {data['journal_entry_id']}",
        f"  Claims created: {data['claims_created']}",
    ]
    if data["claims_assigned"] > 0:
        lines.append(f"  Claims assigned to clusters: {data['claims_assigned']}")
    lines.append(f"  Literature status: {data['literature_status']}")
    for cl in data.get("claims", []):
        cluster_str = f" → {cl['cluster_id']}" if cl.get("cluster_id") else ""
        lines.append(f"    [{cl['id']}] ({cl['claim_type']}) {cl['content']}{cluster_str}")
    return "\n".join(lines)


@tool(category="claims")
async def rka_advance_rq(
    rq_id: str,
    status: str,
    conclusion: str | None = None,
    evidence_cluster_ids: list[str] | None = None,
    *,
    project_id: str,
) -> str:
    """Advance a research question's lifecycle status.

    Tracks RQ progress from open through answered/closed. Optionally stores
    a conclusion and links supporting evidence clusters.

    Args:
        rq_id: Research question decision ID (dec_... with kind=research_question)
        status: open | partially_answered | answered | reframed | closed
        conclusion: Brain's conclusion text (recommended when status=answered)
        evidence_cluster_ids: Clusters that provide the answer (creates justified_by links)
    """
    async with _client(project_id) as c:
        r = await c.post(
            "/api/research-questions/advance",
            json={
                "rq_id": rq_id,
                "status": status,
                "conclusion": conclusion,
                "evidence_cluster_ids": evidence_cluster_ids,
            },
        )
        _raise_with_detail(r)
        data = r.json()

    status_icons = {
        "open": "●",
        "partially_answered": "◐",
        "answered": "✓",
        "reframed": "↻",
        "closed": "○",
    }
    icon = status_icons.get(status, "?")
    lines = [
        f"{icon} RQ {rq_id}: {data.get('previous_status', '?')} → {status}",
        f"  Question: {data.get('question', '')}",
    ]
    if data.get("conclusion_entry_id"):
        lines.append(f"  Conclusion recorded: {data['conclusion_entry_id']}")
    if data.get("evidence_clusters_linked", 0) > 0:
        lines.append(f"  Evidence clusters linked: {data['evidence_clusters_linked']}")
    return "\n".join(lines)


@tool(category="maintenance")
async def rka_check_integrity(*, project_id: str) -> str:
    """Verify knowledge base integrity — check for orphaned edges, missing references, and count mismatches.

    Run periodically or after import to ensure data consistency. Checks:
    - entity_links source/target reference existing entities
    - claim_edges reference existing claims and clusters
    - evidence_clusters.claim_count matches actual claim_edges count
    """
    async with _client(project_id) as c:
        r = await c.get("/api/integrity")
        _raise_with_detail(r)
        data = r.json()

    total = data.get("total_issues", 0)
    if total == 0:
        return "Knowledge base integrity check passed — no issues found."

    lines = [f"## Integrity Check: {total} issues found\n"]
    for issue in data.get("issues", []):
        lines.append(f"### {issue['description']} ({issue['count']})")
        scope = issue.get("scope", "unknown")
        lines.append(f"  Scope: {scope}")
        if scope == "database":
            lines.append("  Database-wide finding; not attributed to the requested project.")
        if issue.get("count_is_exact") is False:
            lines.append(
                "  Count is a bounded diagnostic sample, not an exhaustive database total."
            )
        shown = issue.get("ids", [])[:10]
        if shown:
            lines.append(f"  IDs: {', '.join(shown)}")
        if issue["count"] > 10:
            lines.append(f"  ... and {issue['count'] - 10} more")
        lines.append(f"  Fix: {issue.get('fix_action', 'Review manually')}")
        lines.append("")
    return "\n".join(lines)
