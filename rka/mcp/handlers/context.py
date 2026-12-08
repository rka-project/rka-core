"""Context, summarization and eviction handlers.

Internal handlers reached through the typed ``rka_query`` / ``rka_execute``
dispatch; moved verbatim out of ``rka/mcp/server.py`` (#182).
``rka.mcp.server`` re-exports every name defined here.
"""

from __future__ import annotations

from rka.mcp.embedding_status import (
    embedding_warning,
)
from rka.mcp.core import (
    _client,
    _raise_with_detail,
    tool,
)


# ============================================================
# Phase 2: Context, Summarization, Eviction
# ============================================================


@tool(category="core")
async def rka_get_context(
    topic: str | None = None,
    phase: str | None = None,
    *,
    project_id: str,
) -> str:
    """Get an importance-ranked context package.

    v2.4 (dec_01KQQPD6Y6B362T3K08368BDMP): no token budget, no temperature
    bucketing. Entries are ordered by journal.importance, entity_links
    centrality, and recency. Frontier model context windows make a
    bookkeeper-imposed truncation unnecessary.

    Args:
        topic: Search topic for semantic context retrieval. Omit for an
            importance-ranked overview of recent project state.
        phase: Filter to a specific research phase.
    """
    async with _client(project_id) as c:
        body = {"topic": topic, "phase": phase}
        r = await c.post("/api/context", json={k: v for k, v in body.items() if v is not None})
        _raise_with_detail(r)
        pkg = r.json()

        lines = []
        if pkg.get("topic"):
            lines.append(f"## Context: {pkg['topic']}")
        if pkg.get("phase"):
            lines.append(f"Phase: {pkg['phase']}")
        if pkg.get("note"):
            lines.append(f"ℹ️  {pkg['note']}")

        # v2.4: prefer the new `entries` field (single ranked list).
        # Fall back to legacy `hot_entries` only if the server is older.
        ranked = pkg.get("entries") or pkg.get("hot_entries") or []
        if ranked:
            lines.append(f"\n### Ranked entries ({len(ranked)})")
            lines.extend(ranked)

        if pkg.get("narrative"):
            lines.append("\n### Narrative")
            lines.append(pkg["narrative"])

        if pkg.get("sources"):
            lines.append(f"\n---\nSources: {', '.join(pkg['sources'][:10])}")

        # Context with a topic can use semantic retrieval. Use the same
        # public capability warning as search, without probing the provider.
        warning = embedding_warning({})
        try:
            cap_r = await c.get("/api/capabilities", timeout=2.0)
            if cap_r.status_code == 200:
                warning = embedding_warning(cap_r.json().get("embedding") or {})
        except Exception:
            pass
        if warning:
            lines.append(f"\n{warning}")
        return "\n".join(lines)


@tool(category="session")
async def rka_summarize(
    topic: str | None = None,
    phase: str | None = None,
    entity_ids: list[str] | None = None,
    *,
    project_id: str,
) -> str:
    """On-demand topic summarization. Produces a narrative summary
    stored as a journal entry.

    Args:
        topic: Topic to summarize
        phase: Filter to specific phase
        entity_ids: Specific entity IDs to summarize (overrides topic)
    """
    async with _client(project_id) as c:
        body = {"topic": topic, "phase": phase, "entity_ids": entity_ids}
        r = await c.post("/api/summarize", json={k: v for k, v in body.items() if v is not None})
        _raise_with_detail(r)
        data = r.json()
        return (
            f"Summary created: {data.get('summary_id', 'unknown')}\n"
            f"Sources: {data.get('source_count', 0)}\n\n"
            f"{data.get('summary', '')}"
        )


@tool(category="maintenance")
async def rka_eviction_sweep(dry_run: bool = True, *, project_id: str) -> str:
    """Propose entries for archival based on staleness rules.

    Finds superseded, abandoned, and unreferenced entries that can be
    safely archived. Default is dry_run=True (preview only).

    Args:
        dry_run: If true, show what would be archived without taking action
    """
    async with _client(project_id) as c:
        r = await c.post("/api/eviction-sweep", params={"dry_run": str(dry_run).lower()})
        _raise_with_detail(r)
        data = r.json()
        proposed = data.get("proposed", [])
        if not proposed:
            return "No entries proposed for eviction. Knowledge base is clean."

        lines = [
            f"{'[DRY RUN] ' if data.get('dry_run') else ''}Eviction Proposal: {len(proposed)} entries"
        ]
        for item in proposed:
            lines.append(f"  [{item['entity_type']}] {item['entity_id']}: {item['title']}")
            lines.append(f"    Reason: {item['reason']}")
        return "\n".join(lines)
