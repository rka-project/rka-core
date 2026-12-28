"""Retrieval and search handlers.

Internal handlers reached through the typed ``rka_query`` / ``rka_execute``
dispatch; moved verbatim out of ``rka/mcp/server.py`` (#182).
``rka.mcp.server`` re-exports every name defined here.
"""

from __future__ import annotations

import json

from rka.mcp.embedding_status import (
    embedding_warning,
)
from rka.mcp.result import (
    error_result,
)
from rka.mcp.core import (
    _client,
    _raise_with_detail,
    tool,
)


# ============================================================
# Retrieval & Search
# ============================================================


def _currency_marker(hit: dict) -> str:
    """Render a search hit's currency as text, or empty when it is current.

    `/api/search` returns `status`, `superseded_by` and `stale` per hit, but
    this tool renders hits as lines of text and used to emit only type, id,
    title and snippet. The fields arrived and were dropped, which left the
    exact failure they were added to prevent: a superseded decision printed
    identically to the one that replaced it, and a reader ranking on relevance
    alone could not tell which was in force.

    The marker goes on the header line rather than the snippet, because a
    snippet is truncated and a reader skimming ids should not have to
    read prose to notice that a result is dead.
    """
    superseded_by = hit.get("superseded_by")
    if superseded_by:
        return f"  ⚠ SUPERSEDED → {superseded_by}"
    status = (hit.get("status") or "").strip().lower()
    if status in {"draft", "superseded", "retracted", "abandoned"}:
        return f"  ⚠ {status.upper()}"
    if hit.get("stale"):
        return "  ⚠ STALE"
    currency = hit.get("currentness") or {}
    if currency.get("is_current") is False:
        return "  ⚠ NOT CURRENT: " + ", ".join(currency.get("reasons", []))
    if currency.get("warnings"):
        return "  ⚠ REVIEW: " + ", ".join(currency["warnings"])
    return ""


@tool(category="core")
async def rka_search(
    query: str,
    entity_types: list[str] | None = None,
    limit: int = 20,
    *,
    project_id: str,
) -> str:
    """Search across all research knowledge.

    Results show truncated snippets. Use rka_get(id) to read the full content of any result.

    Args:
        query: Search query
        entity_types: Filter by type — decision | literature | journal | mission
        limit: Max results
    """
    async with _client(project_id) as c:
        body = {"query": query, "entity_types": entity_types, "limit": limit}
        r = await c.post("/api/search", json=body)
        _raise_with_detail(r)
        results = r.json()

        # Backlog one-liner appended at the end of the result block
        # (v2.4 / dec_01KQQPER3XSSBACGZANFJCVQ66). Best-effort: if the
        # /maintenance/summary route is unavailable, omit the line silently.
        backlog_line = ""
        try:
            mr = await c.get("/api/maintenance/summary")
            if mr.status_code == 200:
                backlog = mr.json()
                if backlog.get("total_items", 0) > 0:
                    top = backlog.get("top_categories") or []
                    top_str = ", ".join(f"{c['name']} {c['count']}" for c in top)
                    backlog_line = (
                        f"\n\nMaintenance: {backlog['total_items']} items (top: {top_str})"
                    )
        except Exception:
            pass

        # Affordance C (Mission B): degraded-mode one-liner when embeddings
        # are unavailable so the search-result consumer knows the current
        # output is FTS-only (no semantic recall). Best-effort.
        degraded_line = "\n\n" + embedding_warning({})
        try:
            cap_r = await c.get("/api/capabilities", timeout=2.0)
            if cap_r.status_code == 200:
                caps = cap_r.json()
                warning = embedding_warning(caps.get("embedding") or {})
                degraded_line = "\n\n" + warning if warning else ""
        except Exception:
            pass

        if not results:
            return f"No results for '{query}'{degraded_line}{backlog_line}"
        lines = []
        for res in results:
            lines.append(
                f"[{res['entity_type']}] {res['entity_id']}: {res['title']}{_currency_marker(res)}"
            )
            if res.get("snippet"):
                lines.append(f"  {res['snippet'][:500]}")
        return "\n".join(lines) + degraded_line + backlog_line


@tool(category="core")
async def rka_get(
    id: str,
    *,
    project_id: str,
) -> str:
    """Get the full content of any entity by ID.

    Use this when listing tools (rka_get_journal, rka_search, etc.) truncate
    content and you need to see the complete text. Supports all entity types.

    Args:
        id: Entity ID (e.g. jrn_01..., dec_01..., lit_01..., clm_01..., ecl_01..., mis_01...)
    """
    prefix = id.split("_")[0] if "_" in id else ""
    endpoint_map = {
        "jrn": f"/api/notes/{id}",
        "dec": f"/api/decisions/{id}",
        "lit": f"/api/literature/{id}",
        "clm": f"/api/claims/{id}",
        "ecl": f"/api/clusters/{id}",
        "mis": f"/api/missions/{id}",
        "chk": f"/api/checkpoints/{id}",
    }
    endpoint = endpoint_map.get(prefix)
    if not endpoint:
        return error_result(
            {
                "error": "unknown_id_prefix",
                "message": f"Unknown ID prefix '{prefix}'.",
                "expected": ["jrn_", "dec_", "lit_", "clm_", "ecl_", "mis_", "chk_"],
            }
        )
    params = {}
    if prefix == "ecl":
        params["include_claims"] = "true"
    async with _client(project_id) as c:
        r = await c.get(endpoint, params=params)
        _raise_with_detail(r)
        data = r.json()
        # Format cluster claims inline for readability
        if prefix == "ecl" and data.get("claims"):
            claims = data["claims"]
            claim_summaries = []
            for cl in claims:
                content = cl.get("content", "")[:100]
                if len(cl.get("content", "")) > 100:
                    content += "…"
                v = "✓" if cl.get("verified") else "○"
                claim_summaries.append(
                    {
                        "id": cl["id"],
                        "type": cl.get("claim_type"),
                        "confidence": cl.get("confidence"),
                        "verified": v,
                        "evidence_status": cl.get("evidence_status", "unassessed"),
                        "content": content,
                    }
                )
            data["claims"] = claim_summaries
        return json.dumps(data, indent=2, default=str)


@tool(category="decision")
async def rka_get_decision_tree(
    root_id: str | None = None,
    phase: str | None = None,
    active_only: bool = False,
    *,
    project_id: str,
) -> str:
    """Get the decision tree with linked entities at each node.

    Shows hierarchical decisions with children, chosen options,
    and linked missions/journal entries/literature from entity_links.
    Use rka_get(id) to read the full content of any decision.

    Args:
        root_id: Optional decision ID to get subtree only
        phase: Filter by phase
        active_only: Only show active decisions
    """
    async with _client(project_id) as c:
        params = {}
        if root_id:
            params["root_id"] = root_id
        r = await c.get("/api/graph/decision-tree", params=params)
        _raise_with_detail(r)
        tree = r.json()

        def fmt_node(node, indent=0):
            prefix = "  " * indent
            status = node.get("status", "?")
            chosen = node.get("chosen", "?")
            # Filter by phase/active if requested
            if phase and node.get("phase") != phase:
                return []
            if active_only and status != "active":
                return []
            decided_by = node.get("decided_by", "")
            decided_tag = f", {decided_by}" if decided_by else ""
            lines = [f"{prefix}[{status}{decided_tag}] {node['id']}: {node['question'][:300]}"]
            if chosen:
                lines.append(f"{prefix}  → Chosen: {chosen}")
            for le in node.get("linked_entities", []):
                lines.append(f"{prefix}  ↔ [{le['type']}] {le['id']} ({le['link_type']})")
            for child in node.get("children", []):
                lines.extend(fmt_node(child, indent + 1))
            return lines

        output = []
        for root in tree:
            output.extend(fmt_node(root))
        return "\n".join(output) if output else "No decisions found."


@tool(category="literature")
async def rka_get_literature(
    status: str | None = None,
    query: str | None = None,
    limit: int = 20,
    *,
    project_id: str,
) -> str:
    """Get literature entries.

    Titles are truncated in listings. Use rka_get(id) to read the full record including abstract.

    Args:
        status: to_read | reading | read | cited | excluded
        query: Search in title/abstract
        limit: Max results
    """
    async with _client(project_id) as c:
        params = {"limit": limit}
        if status:
            params["status"] = status
        if query:
            params["query"] = query
        r = await c.get("/api/literature", params=params)
        _raise_with_detail(r)
        entries = r.json()
        if not entries:
            return "No literature entries found."
        lines = []
        for e in entries:
            authors = ", ".join(e.get("authors") or [])[:40]
            lines.append(f"{e['id']} [{e['status']}] {e['title'][:300]}")
            if authors:
                lines.append(f"  {authors} ({e.get('year', '?')})")
        return "\n".join(lines)


@tool(category="journal")
async def rka_get_journal(
    type: str | None = None,
    phase: str | None = None,
    confidence: str | None = None,
    status: str | None = None,
    since: str | None = None,
    limit: int = 20,
    source: str | None = None,
    tags: list[str] | None = None,
    *,
    project_id: str,
) -> str:
    """Get journal entries.

    Content is truncated in listings. Use rka_get(id) to read the full content of any entry.

    Args:
        type: note | log | directive (legacy types like finding/insight also accepted)
        phase: Filter by phase
        confidence: hypothesis | tested | verified | superseded | retracted
        status: draft | active | superseded | retracted
        since: ISO date to filter from
        limit: Max results
        source: brain | executor | pi | web_ui | llm
        tags: Only entries carrying every listed tag
    """
    async with _client(project_id) as c:
        history = {"superseded", "retracted"}
        params = {
            "limit": limit,
            "hide_superseded": status not in history and confidence not in history,
        }
        if type:
            params["type"] = type
        if phase:
            params["phase"] = phase
        if confidence:
            params["confidence"] = confidence
        if status:
            params["status"] = status
        if since:
            params["since"] = since
        if source:
            params["source"] = source
        if tags:
            params["tags"] = list(tags)
        r = await c.get("/api/notes", params=params)
        _raise_with_detail(r)
        entries = r.json()
        if not entries:
            return "No journal entries found."
        lines = []
        for e in entries:
            pi_marker = " [PI]" if e.get("source") == "pi" else ""
            state = e.get("status")
            if state and state != "active":
                pi_marker += f" [{state}]"
            lines.append(
                f"{e['id']} [{e['type']}]{pi_marker} ({e['confidence']}) {e['content'][:500]}"
            )
            if len(e["content"]) > 500:
                lines.append(
                    f"  [truncated] Full record: entity(id='{e['id']}', project_id='{project_id}')"
                )
        return "\n".join(lines)
