"""Maintenance-manifest handler.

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


# ============================================================
# Maintenance manifest
# ============================================================


@tool(category="maintenance")
async def rka_get_pending_maintenance(*, project_id: str, limit: int = 50, offset: int = 0) -> str:
    """Detect knowledge base gaps that need attention. Pure SQL — no LLM needed.

    Returns a compact manifest of:
    (a) entries without tags
    (b) entries without claims extracted
    (c) clusters needing synthesis
    (d) flagged contradictions
    (e) entries missing cross-references (no related_decisions)
    (f) decisions without justified_by links
    (g) missions without motivated_by_decision
    (h) unassigned evidence clusters
    (i) literature entries whose DOI collides with another entry's in a
        different spelling (kept apart when DOIs were normalised, #269)

    Each category includes entity IDs, counts, and suggested fix actions.
    Use at session start to identify maintenance work before proceeding.
    """
    async with _client(project_id) as c:
        r = await c.get("/api/maintenance", params={"limit": limit, "offset": offset})
        _raise_with_detail(r)
        data = r.json()

    total = data["total_items"]
    est = data["estimated_tool_calls"]

    if "returned_count" not in data and (offset != 0 or limit != 50):
        return (
            "Maintenance pagination is unsupported by this backend; the requested page "
            "was not confirmed. Upgrade the backend, or retry with limit=50, offset=0 "
            "for its legacy bounded manifest."
        )
    index = data.get("embedding_index") or {}
    index_lines: list[str] = []
    if index.get("missing_total"):
        missing = {
            kind: count
            for kind, count in (index.get("records_without_current_vector") or {}).items()
            if count
        }
        index_lines.append(
            f"### Embedding index: {index.get('status')}; "
            f"{index.get('missing_total', 0)} records in this project have no current vector"
            + (f" ({', '.join(f'{k}={v}' for k, v in sorted(missing.items()))})" if missing else "")
        )
        if index.get("hint"):
            index_lines.append(index["hint"])
        index_lines.append("")

    if total == 0:
        clean = "Knowledge base is clean — no pending maintenance items."
        return "\n".join([clean, "", *index_lines]).rstrip() if index_lines else clean

    lines = [f"## Pending Maintenance: {total} items (~{est} tool calls to fix)\n"]
    lines.extend(index_lines)
    lines.append(f"Scope: project {project_id}; counts are issue occurrences, not unique entities.")
    if "returned_count" in data:
        lines.append(
            f"Returned: {data['returned_count']} issues; per-category limit={limit}, offset={offset}."
        )
    else:
        lines.append(
            "Legacy backend: counts may be list-capped; pagination and full totals are unconfirmed."
        )
    if data.get("advisory_limits"):
        lines.append(f"Advisory selection caps (not exhaustive): {data['advisory_limits']}")
    for key, cat in data["categories"].items():
        count = cat["count"]
        if count == 0:
            continue
        lines.append(f"### {cat['description']} ({count})")
        ids = cat["ids"]
        # Return the entire requested page; an undisclosed second display cap
        # would make its hidden IDs unreachable through next_offset.
        lines.append(f"  IDs: {', '.join(ids) or '(none on this page)'}")
        for candidate in cat.get("candidates", []):
            lines.append(f"  Dependency: {candidate['id']} → {candidate['decision_id']}")
        for collision in cat.get("collisions", []):
            holder = collision.get("held_by")
            lines.append(
                f"  DOI {collision['doi']!r}: {collision['id']} → "
                + (
                    f"held by {holder} as {collision.get('held_by_doi')!r}"
                    if holder
                    else "no holder"
                )
            )
        if cat.get("has_more"):
            lines.append(
                f"  More: pending_maintenance(project_id='{project_id}', limit={limit}, offset={cat['next_offset']})"
            )
        lines.append(f"  Fix: {cat['fix_action']}")
        lines.append("")

    return "\n".join(lines)
