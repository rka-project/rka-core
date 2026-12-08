"""Summary and session-state handlers.

Internal handlers reached through the typed ``rka_query`` / ``rka_execute``
dispatch; moved verbatim out of ``rka/mcp/server.py`` (#182).
``rka.mcp.server`` re-exports every name defined here.
"""

from __future__ import annotations

from rka.mcp.core import (
    _client,
    _raise_with_detail,
    _session,
    MCPSessionState,
    tool,
)


# ============================================================
# Summaries & QA (NotebookLM-style)
# ============================================================


@tool(category="session")
async def rka_generate_summary(
    scope_type: str = "project",
    scope_id: str | None = None,
    granularity: str = "paragraph",
    *,
    project_id: str,
) -> str:
    """Generate a multi-granularity summary of research progress.

    Gathers evidence from the knowledge base and produces a summary
    with source citations and identified knowledge gaps.

    Args:
        scope_type: What to summarize — project | phase | mission | tag
        scope_id: Scope ID (e.g. phase name, mission ID, tag name). None for project-wide.
        granularity: Detail level — one_line | paragraph | narrative
    """
    async with _client(project_id) as c:
        r = await c.post(
            "/api/summaries/generate",
            json={
                "scope_type": scope_type,
                "scope_id": scope_id,
                "granularity": granularity,
            },
        )
        _raise_with_detail(r)
        d = r.json()
        if "error" in d:
            return f"Summary generation failed: {d['error']}"
        lines = [
            f"Summary ({d.get('granularity', granularity)}) — confidence: {d.get('confidence', '?')}\n"
        ]
        if d.get("one_line"):
            lines.append(f"One-line: {d['one_line']}\n")
        if d.get("paragraph"):
            lines.append(f"Paragraph:\n{d['paragraph']}\n")
        if d.get("narrative"):
            lines.append(f"Narrative:\n{d['narrative']}\n")
        if d.get("key_questions"):
            lines.append("Open questions:")
            for q in d["key_questions"]:
                lines.append(f"  - {q}")
        if d.get("sources"):
            lines.append(f"\nSources cited: {len(d['sources'])}")
            for s in d["sources"][:5]:
                lines.append(
                    f"  [{s['entity_type']}:{s['entity_id']}] {s.get('excerpt', '')[:300]}"
                )
        return "\n".join(lines)


# ============================================================
# Session State
# ============================================================


@tool(category="session")
async def rka_session_digest(*, project_id: str) -> str:
    """Get a compact summary of the current MCP session.

    Args:
        project_id: RKA project ID (prj_...) — required per the v2.6
          project-scoping contract. The session digest pulls
          `/api/status` and `/api/checkpoints` which are both
          project-scoped REST endpoints; threading project_id through
          `_client(project_id)` sets the `X-RKA-Project` header so the
          REST layer scopes correctly. Sibling bug to
          rka_link_literature_to_zotero — both regressed in / after
          PR #32 (v2.6 contract). Without the kwarg this function
          previously NameError'd at the `_client(project_id)` site
          because `project_id` was an undefined symbol.
    """
    session = _session

    lines = [
        "## Session Digest",
        f"Active project: {session.project_id or 'proj_default (implicit)'}",
        f"Tool calls: {session.tool_calls}",
        f"Session started: {session.session_start}",
    ]

    if session.entities_created:
        lines.append(f"\n### Entities Created ({len(session.entities_created)})")
        for entry in session.entities_created:
            lines.append(f"  [{entry['type']}] {entry['id']}: {entry['summary']}")

    if session.decisions_made:
        lines.append(f"\n### Decisions Recorded ({len(session.decisions_made)})")
        for decision_id in session.decisions_made:
            lines.append(f"  {decision_id}")

    if session.checkpoints_raised:
        lines.append(f"\n### Checkpoints Raised ({len(session.checkpoints_raised)})")
        for checkpoint_id in session.checkpoints_raised:
            lines.append(f"  {checkpoint_id}")

    try:
        async with _client(project_id) as c:
            status_r = await c.get("/api/status")
            if status_r.is_success:
                status = status_r.json()
                lines.append("\n### Current Project State")
                lines.append(f"Phase: {status.get('current_phase', '?')}")
                if status.get("summary"):
                    lines.append(f"Summary: {status['summary'][:500]}")
                if status.get("blockers"):
                    lines.append(f"Blockers: {status['blockers']}")

            chk_r = await c.get("/api/checkpoints", params={"status": "open"})
            if chk_r.is_success:
                checkpoints = chk_r.json()
                if checkpoints:
                    lines.append(f"\n### Open Checkpoints ({len(checkpoints)})")
                    for chk in checkpoints[:5]:
                        flag = "🔴" if chk.get("blocking") else "🟡"
                        lines.append(f"  {flag} {chk['id']}: {chk['description'][:300]}")
    except Exception:
        pass

    lines.append(
        "\n---\nUse this digest as the compact session context instead of retaining earlier tool output."
    )
    return "\n".join(lines)


@tool(category="session")
async def rka_reset_session() -> str:
    """Reset MCP session tracking state without restarting the MCP server.

    Clears the tool-call counter, entities-created log, decisions-made log,
    and the per-project session_start fired-marker set. v2.6+: there is no
    'active project' to preserve since every tool call carries project_id
    explicitly.
    """
    # Reset in place. rka.mcp.core (the tool-call counter, the session_start
    # markers, _record_entity) and the other handler modules hold this same
    # object, so rebinding the name here would reset none of them.
    vars(_session).clear()
    vars(_session).update(vars(MCPSessionState()))
    return "Session state reset. Tool-call counter, entity log, and session_start fired-markers cleared."
