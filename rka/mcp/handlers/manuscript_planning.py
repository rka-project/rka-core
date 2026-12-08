"""Frozen manuscript-planning compatibility handlers.

Internal handlers reached through the typed ``rka_query`` / ``rka_execute``
dispatch; moved verbatim out of ``rka/mcp/server.py`` (#182).
``rka.mcp.server`` re-exports every name defined here.
"""

from __future__ import annotations

import json

from rka.mcp.core import (
    _client,
    _raise_with_detail,
    _strip_none,
    tool,
)


@tool(category="manuscript_planning")
async def rka_get_planning_branches(
    branch_id: str | None = None,
    manuscript_id: str | None = None,
    include_archived: bool = True,
    *,
    project_id: str,
) -> str:
    """List planning branches or fetch one exact effective snapshot."""
    async with _client(project_id) as c:
        if branch_id:
            response = await c.get(f"/api/planning/branches/{branch_id}")
        else:
            response = await c.get(
                "/api/planning/branches",
                params=_strip_none(
                    {
                        "manuscript_id": manuscript_id,
                        "include_archived": include_archived,
                    }
                ),
            )
        _raise_with_detail(response)
    return json.dumps(response.json(), indent=2)


@tool(category="manuscript_planning")
async def rka_resume_planning(
    manuscript_id: str | None = None,
    *,
    project_id: str,
) -> str:
    """Resume the exact selected branch for a project or manuscript context."""
    async with _client(project_id) as c:
        response = await c.get(
            "/api/planning/resume",
            params=_strip_none({"manuscript_id": manuscript_id}),
        )
        _raise_with_detail(response)
    return json.dumps(response.json(), indent=2)


@tool(category="manuscript_planning")
async def rka_compare_planning_branches(
    base_branch_id: str,
    other_branch_id: str,
    *,
    project_id: str,
) -> str:
    """Compare two same-context planning branches without mutating either."""
    async with _client(project_id) as c:
        response = await c.get(
            "/api/planning/branches/compare",
            params={
                "base_branch_id": base_branch_id,
                "other_branch_id": other_branch_id,
            },
        )
        _raise_with_detail(response)
    return json.dumps(response.json(), indent=2)


@tool(category="manuscript_planning")
async def rka_get_planning_artifact_versions(
    artifact_id: str,
    *,
    project_id: str,
) -> str:
    """Read every immutable version of one planning artifact."""
    async with _client(project_id) as c:
        response = await c.get(f"/api/planning/artifacts/{artifact_id}/versions")
        _raise_with_detail(response)
    return json.dumps(response.json(), indent=2)


@tool(category="manuscript_planning")
async def rka_get_planning_argument_workflow(
    branch_id: str,
    *,
    project_id: str,
) -> str:
    """Read deterministic seed-to-contribution guidance for one branch."""
    async with _client(project_id) as c:
        response = await c.get(f"/api/planning/branches/{branch_id}/argument-workflow")
        _raise_with_detail(response)
    return json.dumps(response.json(), indent=2)


@tool(category="manuscript_planning")
async def rka_get_planning_promotions(
    branch_id: str,
    *,
    project_id: str,
) -> str:
    """Read append-only candidate promotion lineage for one branch."""
    async with _client(project_id) as c:
        response = await c.get(f"/api/planning/branches/{branch_id}/promotions")
        _raise_with_detail(response)
    return json.dumps(response.json(), indent=2)


@tool(category="manuscript_planning")
async def rka_get_planning_evaluation_workflow(
    branch_id: str,
    *,
    project_id: str,
) -> str:
    """Resolve exact claim, experiment, observation, and locator readiness."""
    async with _client(project_id) as c:
        response = await c.get(f"/api/planning/branches/{branch_id}/evaluation-workflow")
        _raise_with_detail(response)
    return json.dumps(response.json(), indent=2)


@tool(category="manuscript_planning")
async def rka_get_planning_evaluation_events(
    branch_id: str,
    *,
    project_id: str,
) -> str:
    """Read immutable mission and result-unit lineage for an evaluation branch."""
    async with _client(project_id) as c:
        response = await c.get(f"/api/planning/branches/{branch_id}/evaluation-events")
        _raise_with_detail(response)
    return json.dumps(response.json(), indent=2)


@tool(category="manuscript_planning")
async def rka_create_planning_branch(payload: dict, *, project_id: str) -> str:
    """Create a project- or manuscript-scoped planning branch."""
    async with _client(project_id) as c:
        response = await c.post("/api/planning/branches", json=payload)
        _raise_with_detail(response)
    return json.dumps(response.json(), indent=2)


@tool(category="manuscript_planning")
async def rka_transition_planning_branch(
    branch_id: str,
    payload: dict,
    *,
    project_id: str,
) -> str:
    """Select, activate, archive, or supersede one planning branch."""
    async with _client(project_id) as c:
        response = await c.post(
            f"/api/planning/branches/{branch_id}/transition",
            json=payload,
        )
        _raise_with_detail(response)
    return json.dumps(response.json(), indent=2)


@tool(category="manuscript_planning")
async def rka_append_planning_artifact_version(
    branch_id: str,
    payload: dict,
    *,
    project_id: str,
) -> str:
    """Append an immutable typed planning-artifact version."""
    async with _client(project_id) as c:
        response = await c.post(
            f"/api/planning/branches/{branch_id}/artifacts",
            json=payload,
        )
        _raise_with_detail(response)
    return json.dumps(response.json(), indent=2)


@tool(category="manuscript_planning")
async def rka_promote_planning_research_question(
    branch_id: str,
    payload: dict,
    *,
    project_id: str,
) -> str:
    """Promote one selected RQ candidate into a PI decision."""
    async with _client(project_id) as c:
        response = await c.post(
            f"/api/planning/branches/{branch_id}/promote-rq",
            json=payload,
        )
        _raise_with_detail(response)
    return json.dumps(response.json(), indent=2)


@tool(category="manuscript_planning")
async def rka_prepare_planning_contribution(
    branch_id: str,
    payload: dict,
    *,
    project_id: str,
) -> str:
    """Prepare a guarded semantic proposal for one selected contribution."""
    async with _client(project_id) as c:
        response = await c.post(
            f"/api/planning/branches/{branch_id}/prepare-contribution",
            json=payload,
        )
        _raise_with_detail(response)
    return json.dumps(response.json(), indent=2)


@tool(category="manuscript_planning")
async def rka_ratify_planning_contribution(
    branch_id: str,
    payload: dict,
    *,
    project_id: str,
) -> str:
    """Ratify exact applied contribution wording against a PI decision."""
    async with _client(project_id) as c:
        response = await c.post(
            f"/api/planning/branches/{branch_id}/ratify-contribution",
            json=payload,
        )
        _raise_with_detail(response)
    return json.dumps(response.json(), indent=2)


@tool(category="manuscript_planning")
async def rka_create_planning_evaluation_mission(
    branch_id: str,
    payload: dict,
    *,
    project_id: str,
) -> str:
    """Create one canonical mission for a selected missing-evidence slot."""
    async with _client(project_id) as c:
        response = await c.post(
            f"/api/planning/branches/{branch_id}/evaluation-missions",
            json=payload,
        )
        _raise_with_detail(response)
    return json.dumps(response.json(), indent=2)


@tool(category="manuscript_planning")
async def rka_prepare_planning_evaluation_result(
    branch_id: str,
    payload: dict,
    *,
    project_id: str,
) -> str:
    """Prepare a bounded result-unit proposal from exactly located evidence."""
    async with _client(project_id) as c:
        response = await c.post(
            f"/api/planning/branches/{branch_id}/evaluation-result-proposals",
            json=payload,
        )
        _raise_with_detail(response)
    return json.dumps(response.json(), indent=2)


@tool(category="manuscript")
async def rka_prepare_manuscript_outline_proposal(
    manuscript_id: str,
    payload: dict,
    *,
    project_id: str,
) -> str:
    """Prepare an outline edit/expand/condense/reorder proposal; never auto-apply."""
    async with _client(project_id) as c:
        response = await c.post(
            f"/api/manuscripts/{manuscript_id}/outline/proposals",
            json=payload,
        )
        _raise_with_detail(response)
    return json.dumps(response.json(), indent=2)
