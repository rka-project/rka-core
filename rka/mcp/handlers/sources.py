"""Source registration and interpretation-candidate handlers.

Internal handlers reached through the typed ``rka_query`` / ``rka_execute``
dispatch; moved verbatim out of ``rka/mcp/server.py`` (#182).
``rka.mcp.server`` re-exports every name defined here.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os

from rka.mcp.core import (
    _client,
    _raise_with_detail,
    _record_entity,
    _strip_none,
    tool,
)


@tool(category="artifacts")
async def rka_get_sources(
    source_id: str | None = None,
    source_kind: str | None = None,
    ownership_kind: str | None = None,
    limit: int = 50,
    *,
    project_id: str,
) -> str:
    """List registered sources or fetch one source's provenance and admissions."""
    async with _client(project_id) as c:
        if source_id:
            response = await c.get(f"/api/sources/{source_id}")
        else:
            response = await c.get(
                "/api/sources",
                params=_strip_none(
                    {
                        "source_kind": source_kind,
                        "ownership_kind": ownership_kind,
                        "limit": limit,
                    }
                ),
            )
        _raise_with_detail(response)
    return json.dumps(response.json(), indent=2, ensure_ascii=False)


def _read_registered_source_file(filepath: str) -> tuple[str, str, str]:
    """Read bounded host-local bytes only beneath operator-configured roots."""
    from rka.infra.file_access import FileAccessPolicy

    raw_limit = os.environ.get("RKA_REGISTERED_SOURCE_MAX_BYTES", str(50 * 1024 * 1024))
    try:
        max_bytes = int(raw_limit)
    except ValueError as exc:
        raise ValueError("RKA_REGISTERED_SOURCE_MAX_BYTES must be an integer") from exc
    if not 1 <= max_bytes <= 500 * 1024 * 1024:
        raise ValueError("RKA_REGISTERED_SOURCE_MAX_BYTES must be between 1 and 524288000")
    policy = FileAccessPolicy.host()
    path = policy.authorize(filepath)
    payload = policy.read_bytes(path, max_bytes=max_bytes)
    return (
        base64.b64encode(payload).decode("ascii"),
        path.name,
        hashlib.sha256(payload).hexdigest(),
    )


@tool(category="artifacts")
async def rka_register_source(
    source_kind: str,
    registered_by: str,
    title: str | None = None,
    filepath: str | None = None,
    pasted_text: str | None = None,
    stable_locator: str | None = None,
    mime: str | None = None,
    expected_content_hash: str | None = None,
    ownership_kind: str = "unknown",
    ownership_note: str | None = None,
    provenance: dict | None = None,
    *,
    project_id: str,
) -> str:
    """Register local bytes or a locator; never fetch or create canonical knowledge.

    ``filepath`` is read by this host-side MCP process, then sent to Core as
    bounded base64 bytes. The Docker REST service never needs access to the
    host path.
    """
    content_base64: str | None = None
    filename: str | None = None
    if filepath is not None:
        content_base64, filename, actual_hash = await asyncio.to_thread(
            _read_registered_source_file,
            filepath,
        )
        if (
            expected_content_hash is not None
            and expected_content_hash.strip().lower() != actual_hash
        ):
            raise ValueError("source content hash does not match expected_content_hash")
        expected_content_hash = actual_hash
        filepath = None
    payload = _strip_none(
        {
            "source_kind": source_kind,
            "registered_by": registered_by,
            "title": title,
            "filepath": filepath,
            "pasted_text": pasted_text,
            "content_base64": content_base64,
            "filename": filename,
            "stable_locator": stable_locator,
            "mime": mime,
            "expected_content_hash": expected_content_hash,
            "ownership_kind": ownership_kind,
            "ownership_note": ownership_note,
            "provenance": provenance or {},
        }
    )
    async with _client(project_id) as c:
        response = await c.post("/api/sources", json=payload)
        _raise_with_detail(response)
    result = response.json()
    source = result.get("source") or {}
    if source.get("id"):
        _record_entity("registered_source", source["id"], source.get("title", "")[:80])
    return json.dumps(result, indent=2, ensure_ascii=False)


@tool(category="artifacts")
async def rka_admit_source_interpretation(
    source_id: str,
    candidate_id: str,
    expected_revision: int,
    target_type: str,
    target_id: str,
    actor: str,
    reason: str,
    grounding_verified: bool,
    *,
    project_id: str,
) -> str:
    """Explicitly admit one grounded candidate to an existing canonical target."""
    payload = {
        "candidate_id": candidate_id,
        "expected_revision": expected_revision,
        "target_type": target_type,
        "target_id": target_id,
        "actor": actor,
        "reason": reason,
        "grounding_verified": grounding_verified,
    }
    async with _client(project_id) as c:
        response = await c.post(f"/api/sources/{source_id}/admissions", json=payload)
        _raise_with_detail(response)
    return json.dumps(response.json(), indent=2, ensure_ascii=False)


@tool(category="claims")
async def rka_create_interpretation_candidate(
    source_type: str,
    source_id: str,
    locator_kind: str,
    statement: str,
    epistemic_kind: str,
    created_by: str,
    extraction_tool: str,
    locator_start: int | None = None,
    locator_end: int | None = None,
    locator_value: str | None = None,
    scope_conditions: list[str] | None = None,
    uncertainty: str = "unknown",
    uncertainty_note: str | None = None,
    falsifier: str | None = None,
    proposed_claim_type: str | None = None,
    extraction_model: str | None = None,
    *,
    project_id: str,
) -> str:
    """Create one reviewable interpretation without creating a claim."""
    payload = _strip_none(
        {
            "source_type": source_type,
            "source_id": source_id,
            "locator_kind": locator_kind,
            "locator_start": locator_start,
            "locator_end": locator_end,
            "locator_value": locator_value,
            "statement": statement,
            "epistemic_kind": epistemic_kind,
            "scope_conditions": scope_conditions or [],
            "uncertainty": uncertainty,
            "uncertainty_note": uncertainty_note,
            "falsifier": falsifier,
            "proposed_claim_type": proposed_claim_type,
            "created_by": created_by,
            "extraction_tool": extraction_tool,
            "extraction_model": extraction_model,
        }
    )
    async with _client(project_id) as c:
        response = await c.post("/api/interpretations", json=payload)
        _raise_with_detail(response)
    candidate = response.json()
    _record_entity(
        "interpretation_candidate",
        candidate["id"],
        candidate["statement"][:80],
    )
    return json.dumps(candidate, indent=2)


@tool(category="claims")
async def rka_triage_interpretation_candidate(
    candidate_id: str,
    action: str,
    expected_revision: int,
    actor: str,
    reason: str | None = None,
    target_candidate_id: str | None = None,
    target_entity_id: str | None = None,
    grounding_verified: bool = False,
    claim_confidence: float = 0.5,
    evidence_role: str | None = None,
    *,
    project_id: str,
) -> str:
    """Apply one revision-guarded review or promotion action."""
    payload = _strip_none(
        {
            "action": action,
            "expected_revision": expected_revision,
            "actor": actor,
            "reason": reason,
            "target_candidate_id": target_candidate_id,
            "target_entity_id": target_entity_id,
            "grounding_verified": grounding_verified,
            "claim_confidence": claim_confidence,
            "evidence_role": evidence_role,
        }
    )
    async with _client(project_id) as c:
        response = await c.post(
            f"/api/interpretations/{candidate_id}/triage",
            json=payload,
        )
        _raise_with_detail(response)
    return json.dumps(response.json(), indent=2)
