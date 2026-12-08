"""Semantic-patch proposal handlers.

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


@tool(category="semantic_patches")
async def rka_get_semantic_patch_proposals(
    proposal_id: str | None = None,
    status: str | None = None,
    limit: int = 100,
    *,
    project_id: str,
) -> str:
    """List semantic proposals or fetch one exact proposal, diff, and history."""
    async with _client(project_id) as c:
        if proposal_id:
            response = await c.get(f"/api/semantic-patches/proposals/{proposal_id}")
        else:
            response = await c.get(
                "/api/semantic-patches/proposals",
                params=_strip_none({"status": status, "limit": limit}),
            )
        _raise_with_detail(response)
    return json.dumps(response.json(), indent=2)


@tool(category="semantic_patches")
async def rka_get_semantic_patch_schema(*, project_id: str) -> str:
    """Get the exact host-agent JSON schema for a generated proposal draft."""
    async with _client(project_id) as c:
        response = await c.get("/api/semantic-patches/schema")
        _raise_with_detail(response)
    return json.dumps(response.json(), indent=2)


@tool(category="semantic_patches")
async def rka_prepare_semantic_patch_context(payload: dict, *, project_id: str) -> str:
    """Persist the exact AI disclosure manifest before host or local generation."""
    async with _client(project_id) as c:
        response = await c.post("/api/semantic-patches/context-manifests", json=payload)
        _raise_with_detail(response)
    return json.dumps(response.json(), indent=2)


@tool(category="semantic_patches")
async def rka_create_semantic_patch_proposal(payload: dict, *, project_id: str) -> str:
    """Create and validate a proposal without mutating its targets."""
    async with _client(project_id) as c:
        response = await c.post("/api/semantic-patches/proposals", json=payload)
        _raise_with_detail(response)
    return json.dumps(response.json(), indent=2)


@tool(category="semantic_patches")
async def rka_apply_semantic_patch_proposal(
    proposal_id: str,
    payload: dict,
    *,
    project_id: str,
) -> str:
    """Request apply; the REST gate rejects AI/MCP transport actors."""
    async with _client(project_id) as c:
        response = await c.post(
            f"/api/semantic-patches/proposals/{proposal_id}/apply", json=payload
        )
        _raise_with_detail(response)
    return json.dumps(response.json(), indent=2)


@tool(category="semantic_patches")
async def rka_reject_semantic_patch_proposal(
    proposal_id: str,
    payload: dict,
    *,
    project_id: str,
) -> str:
    """Request rejection; the REST gate rejects AI/MCP transport actors."""
    async with _client(project_id) as c:
        response = await c.post(
            f"/api/semantic-patches/proposals/{proposal_id}/reject", json=payload
        )
        _raise_with_detail(response)
    return json.dumps(response.json(), indent=2)


@tool(category="semantic_patches")
async def rka_generate_lm_studio_semantic_patch(payload: dict, *, project_id: str) -> str:
    """Ask configured local LM Studio for a proposal; never auto-apply it."""
    async with _client(project_id) as c:
        response = await c.post("/api/semantic-patches/providers/lm-studio/proposals", json=payload)
        _raise_with_detail(response)
    return json.dumps(response.json(), indent=2)
