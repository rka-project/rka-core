"""Project selection and project state handlers.

Internal handlers reached through the typed ``rka_query`` / ``rka_execute``
dispatch; moved verbatim out of ``rka/mcp/server.py`` (#182).
``rka.mcp.server`` re-exports every name defined here.
"""

from __future__ import annotations

import json

from rka.mcp.embedding_status import (
    embedding_summary,
    embedding_warning,
)
from rka.mcp.core import (
    _client,
    _raise_with_detail,
    tool,
)


# ============================================================
# Project Selection
# ============================================================


@tool(category="core")
async def rka_portfolio_overview(active_only: bool = False, active_days: int = 30) -> str:
    """Open work per project, across all projects. Unscoped; counts only."""
    async with _client() as c:
        r = await c.get(
            "/api/projects/overview",
            params={"active_only": str(active_only).lower(), "active_days": active_days},
        )
        _raise_with_detail(r)
    return json.dumps(r.json(), indent=2)


@tool(category="core")
async def rka_list_projects() -> str:
    """List all available projects.

    Unscoped (no project_id required). Use this to discover available
    project_ids before passing them to other tools.
    """
    async with _client() as c:
        r = await c.get("/api/projects")
        _raise_with_detail(r)
        projects = r.json()

    lines = ["## Projects", ""]
    for p in projects:
        desc = f" — {p['description']}" if p.get("description") else ""
        lines.append(f"- **{p['id']}**: {p['name']}{desc}")
    if not projects:
        lines.append("No projects found.")
    lines.append("")
    lines.append(
        "**Note (v2.6+):** there is no longer an 'active project' concept "
        "at the MCP layer. Every project-scoped tool requires `project_id` "
        "explicitly. Pass the desired project_id from the list above to "
        "every subsequent rka_* call."
    )
    return "\n".join(lines)


@tool(category="core")
async def rka_create_project(
    name: str,
    description: str | None = None,
) -> str:
    """Create a new research project.

    Unscoped (no project_id required — this CREATES one). Returns the
    new project_id; pass that to subsequent rka_* tool calls.

    Args:
        name: Human-readable project name (e.g. "Climate Policy Analysis")
        description: Brief description of the research project
    """
    async with _client() as c:
        body = {"name": name}
        if description:
            body["description"] = description
        r = await c.post("/api/projects", json=body)
        _raise_with_detail(r)
        project = r.json()

    return (
        f"Created project **{project['name']}** (`{project['id']}`).\n\n"
        f'Pass `project_id="{project["id"]}"` to every subsequent rka_* '
        f"tool call to operate on this project. There is no 'active project' "
        f"concept at the MCP layer in v2.6+."
    )


# ============================================================
# Project State
# ============================================================


@tool(category="core")
async def rka_get_status(*, project_id: str) -> str:
    """Get full project state: phase, active mission, open checkpoints, metrics."""
    async with _client(project_id) as c:
        # Gather all status info in parallel-ish (sequential for simplicity)
        status_r = await c.get("/api/status")
        _raise_with_detail(status_r)
        status = status_r.json()

        missions_r = await c.get("/api/missions", params={"status": "active", "limit": 1})
        active_missions = missions_r.json() if missions_r.status_code == 200 else []

        chk_r = await c.get("/api/checkpoints", params={"status": "open"})
        open_chks = chk_r.json() if chk_r.status_code == 200 else []

        # Backlog summary (v2.4 / dec_01KQQPER3XSSBACGZANFJCVQ66). Best-effort:
        # if the route is unavailable or errors, we silently omit the line.
        backlog = None
        try:
            mr = await c.get("/api/maintenance/summary", params={"include_handover": True})
            if mr.status_code == 200:
                backlog = mr.json()
        except Exception:
            backlog = None

        lines = [
            f"## Project: {status['project_name']}",
            f"Phase: {status.get('current_phase', 'not set')}",
        ]
        if status.get("updated_at"):
            lines.append(f"Status updated: {status['updated_at']}")
        if backlog and backlog.get("handover_review"):
            from rka.mcp.handlers.freshness import handover_warning

            lines.append(handover_warning(backlog["handover_review"]))
        if status.get("summary"):
            lines.append(f"Summary: {status['summary']}")
        if status.get("blockers"):
            lines.append(f"⚠️ Blockers: {status['blockers']}")

        if active_missions:
            m = active_missions[0]
            n_tasks = len(m.get("tasks") or [])
            lines.append(f"\n### Active Mission: {m['id']}")
            lines.append(f"Objective: {m['objective'][:500]}")
            lines.append(f"Tasks: {n_tasks}")

        if open_chks:
            lines.append(f"\n### Open Checkpoints: {len(open_chks)}")
            for chk in open_chks[:5]:
                flag = "🔴" if chk.get("blocking") else "🟡"
                lines.append(f"  {flag} {chk['id']}: {chk['description'][:300]}")

        if backlog and backlog.get("total_items", 0) > 0:
            top = backlog.get("top_categories") or []
            top_str = ", ".join(f"{c['name']} {c['count']}" for c in top)
            lines.append(f"\nMaintenance: {backlog['total_items']} items (top: {top_str})")

        # Best-effort discovery: an old/missing endpoint must not prevent
        # status reads, but must not imply complete semantic coverage either.
        #
        # Mission D (v2.4.0) removed the `llm` field from
        # /api/capabilities per the LLM-capability-removal directive
        # (jrn_01KRNZBS50K250HHHHEC58E4GC). The llm line is rendered
        # conditionally so a future re-introduction works without code
        # changes here.
        caps = {}
        try:
            cap_r = await c.get("/api/capabilities", timeout=2.0)
            if cap_r.status_code == 200:
                payload = cap_r.json()
                if isinstance(payload, dict):
                    caps = payload
        except Exception:
            pass
        emb = caps.get("embedding") or {}
        if not isinstance(emb, dict):
            emb = {}
        lines.append("\n### Capabilities")
        lines.append(f"  {embedding_summary(emb)}")
        index = (backlog or {}).get("embedding_index") or {}
        if index.get("coverage_basis") == "metadata_only":
            lines.append(
                f"  Project index metadata: {index['matching_metadata_rows']}/{index['source_rows']} "
                "source rows match the model and dimension. Vector contents not verified."
            )
        warning = embedding_warning(emb)
        if warning:
            lines.append(f"  {warning}")
        if "llm" in caps:
            llm = caps["llm"] or {}
            if not isinstance(llm, dict):
                llm = {}
            llm_status = (
                "✓ available"
                if llm.get("available")
                else f"✗ unavailable ({llm.get('reason_unavailable') or 'unknown'})"
            )
            lines.append(f"  llm:       {llm_status}")

        return "\n".join(lines)


@tool(category="core")
async def rka_update_status(
    current_phase: str | None = None,
    summary: str | None = None,
    blockers: str | list[str] | None = None,
    metrics: dict | None = None,
    *,
    content: str | None = None,  # v2.6.1 additive alias for summary
    project_id: str,
) -> str:
    """PRIMARY FIELD: summary. Update project state.

    Args:
        current_phase: New phase
        summary: Updated project summary (PRIMARY FIELD).
        blockers: Replacement blockers. Pass an empty list to clear them.
        metrics: Key metrics dict
        content: v2.6.1 additive alias for `summary` — accepted so
            LLMs that extrapolate the universal "content is the body
            field" pattern still succeed. Collision rule: explicit
            `summary` wins; supplying both with different values
            raises 400.
    """
    # v2.6.1 — additive `content` alias for `summary`.
    if summary is None and content is not None:
        summary = content
    elif summary is not None and content is not None and summary != content:
        raise ValueError(
            "rka_execute(operation='update_status'): pass either `summary` or `content` "
            "(additive alias), not both with different values"
        )

    async with _client(project_id) as c:
        body = {
            "current_phase": current_phase,
            "summary": summary,
            "blockers": blockers,
            "metrics": metrics,
        }
        r = await c.put("/api/status", json={k: v for k, v in body.items() if v is not None})
        _raise_with_detail(r)
        return "Status updated"
