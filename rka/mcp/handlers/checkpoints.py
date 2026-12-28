"""Checkpoint and gate handlers.

Internal handlers reached through the typed ``rka_query`` / ``rka_execute``
dispatch; moved verbatim out of ``rka/mcp/server.py`` (#182).
``rka.mcp.server`` re-exports every name defined here.
"""

from __future__ import annotations

import json

from datetime import (
    datetime,
    timezone,
)
from rka.mcp.core import (
    _client,
    _raise_with_detail,
    _session,
    CheckpointTypeLiteral,
    tool,
)


# ============================================================
# Checkpoints
# ============================================================


@tool(category="checkpoint")
async def rka_submit_checkpoint(
    mission_id: str,
    type: CheckpointTypeLiteral,
    description: str | None = None,
    task_reference: str | None = None,
    context: str | None = None,
    options: list[dict] | None = None,
    recommendation: str | None = None,
    blocking: bool = True,
    *,
    content: str | None = None,  # v2.6.1 additive alias for description
    project_id: str,
) -> str:
    """PRIMARY FIELD: description. Submit a checkpoint — escalate a
    decision/question to Brain/PI.

    Args:
        mission_id: Current mission ID
        type: decision | clarification | inspection | gate
        description: What needs resolving (PRIMARY FIELD).
        task_reference: Which task triggered this
        context: Additional context
        options: Possible options [{label, description, consequence}]
        recommendation: Executor's non-binding recommendation
        blocking: Whether this blocks further progress
        content: v2.6.1 additive alias for `description` — accepted
            so LLMs that extrapolate the universal "content is the
            body field" pattern from rka_add_note still succeed.
            Collision rule: explicit `description` wins; supplying
            both raises 400.
    """
    # v2.6.1 — additive `content` alias for `description`. Phase-X²' polish
    # sibling on the orchestrator side has the same alias on the adapter;
    # this server-side acceptance closes the gap so the alias works even
    # for direct MCP callers (not just orchestrator-routed calls).
    if description is None and content is not None:
        description = content
    elif description is not None and content is not None and description != content:
        raise ValueError(
            "rka_execute(operation='submit_checkpoint'): pass either `description` or "
            "`content` (additive alias), not both with different values"
        )
    if not description:
        raise ValueError(
            "rka_execute(operation='submit_checkpoint'): `description` (or its alias `content`) is required"
        )

    async with _client(project_id) as c:
        body = {
            "mission_id": mission_id,
            "type": type,
            "description": description,
            "task_reference": task_reference,
            "context": context,
            "options": options,
            "recommendation": recommendation,
            "blocking": blocking,
        }
        r = await c.post("/api/checkpoints", json={k: v for k, v in body.items() if v is not None})
        _raise_with_detail(r)
        d = r.json()
        _session.checkpoints_raised.append(d["id"])
        return (
            f"Checkpoint {d['id']} created ({type}, {'blocking' if blocking else 'non-blocking'})"
        )


@tool(category="checkpoint")
async def rka_get_checkpoints(status: str = "open", *, project_id: str) -> str:
    """Get checkpoints. Defaults to open checkpoints.

    Args:
        status: open | resolved | dismissed | all
    """
    async with _client(project_id) as c:
        # Omission also requests all rows on older Core versions.
        r = await c.get("/api/checkpoints", params={} if status == "all" else {"status": status})
        _raise_with_detail(r)
        chks = r.json()
        if not chks:
            return "No checkpoints." if status == "all" else f"No {status} checkpoints."
        lines = []
        for chk in chks:
            state = chk["status"]
            flag = "🔴 BLOCKING" if state == "open" and chk.get("blocking") else "•"
            flag += f" status={state}"
            desc = chk.get("description", "")
            # Format gate checkpoints with structured metadata
            if chk.get("type") == "gate":
                try:
                    meta = json.loads(desc)
                    gate_label = meta.get("gate_type", "gate").replace("_", " ").title()
                    n_deliverables = len(meta.get("deliverables", []))
                    n_criteria = len(meta.get("pass_criteria", []))
                    gate_status = meta.get("status", "pending")
                    if chk.get("status") == "resolved":
                        try:
                            res = json.loads(chk.get("resolution", "{}"))
                            gate_status = res.get("verdict", "resolved")
                        except (json.JSONDecodeError, TypeError):
                            gate_status = "resolved"
                    lines.append(
                        f"{flag} {chk['id']} [Gate: {gate_label}] verdict={gate_status} ({n_deliverables} deliverables, {n_criteria} criteria)"
                    )
                except (json.JSONDecodeError, TypeError, AttributeError):
                    lines.append(f"{flag} {chk['id']} [gate]: {desc[:300]}")
            else:
                lines.append(f"{flag} {chk['id']} [{chk['type']}]: {desc[:300]}")
        return "\n".join(lines)


@tool(category="checkpoint")
async def rka_resolve_checkpoint(
    id: str,
    resolution: str,
    resolved_by: str,
    rationale: str | None = None,
    create_decision: bool = False,
    *,
    project_id: str,
) -> str:
    """Resolve a checkpoint.

    Args:
        id: Checkpoint ID
        resolution: The resolution decision
        resolved_by: pi | brain
        rationale: Why this resolution
        create_decision: Also create a linked decision node
    """
    async with _client(project_id) as c:
        body = {
            "resolution": resolution,
            "resolved_by": resolved_by,
            "rationale": rationale,
            "create_decision": create_decision,
        }
        r = await c.put(f"/api/checkpoints/{id}/resolve", json=body)
        _raise_with_detail(r)
        return f"Checkpoint {id} resolved by {resolved_by}"


@tool(category="checkpoint")
async def rka_create_gate(
    mission_id: str,
    gate_type: str,
    deliverables: list[str],
    pass_criteria: list[str],
    assumptions_to_verify: list[str] | None = None,
    *,
    project_id: str,
) -> str:
    """Create a validation gate checkpoint for a mission.

    Gates are go/no-go decision points at critical transitions.
    The gate blocks progress until the Brain evaluates it.

    Args:
        mission_id: The mission this gate belongs to
        gate_type: problem_framing | plan_validation | evidence_review | synthesis_validation
        deliverables: List of required deliverables before the gate can be evaluated
        pass_criteria: List of specific, testable conditions that must be met to pass
        assumptions_to_verify: Assumptions that should be checked during evaluation
    """
    valid_types = ("problem_framing", "plan_validation", "evidence_review", "synthesis_validation")
    if gate_type not in valid_types:
        raise Exception(f"Invalid gate_type: {gate_type}. Must be one of {valid_types}")

    description = json.dumps(
        {
            "gate_type": gate_type,
            "deliverables": deliverables,
            "pass_criteria": pass_criteria,
            "assumptions_to_verify": assumptions_to_verify or [],
            "status": "pending",
        }
    )

    async with _client(project_id) as c:
        body = {
            "mission_id": mission_id,
            "type": "gate",
            "description": description,
            "blocking": True,
        }
        r = await c.post("/api/checkpoints", json=body)
        _raise_with_detail(r)
        d = r.json()
        _session.checkpoints_raised.append(d["id"])

    gate_label = gate_type.replace("_", " ").title()
    lines = [
        f"🚦 Gate created: {d['id']} [{gate_label}]",
        f"  Mission: {mission_id}",
        f"  Deliverables: {len(deliverables)} items",
        f"  Pass criteria: {len(pass_criteria)} conditions",
    ]
    if assumptions_to_verify:
        lines.append(f"  Assumptions to verify: {len(assumptions_to_verify)}")
    lines.append("  Status: PENDING — gate blocks until evaluated")
    return "\n".join(lines)


@tool(category="checkpoint")
async def rka_evaluate_gate(
    gate_id: str,
    verdict: str,
    notes: str,
    assumption_status: dict[str, str] | None = None,
    *,
    project_id: str,
) -> str:
    """Evaluate a validation gate and record the verdict.

    If any assumption is 'invalidated', auto-flags the related decision as stale.

    Args:
        gate_id: The gate checkpoint ID (chk_...)
        verdict: go | kill | hold | recycle
        notes: Brain's evaluation rationale
        assumption_status: Map of assumption text → validated | unvalidated | invalidated
    """
    valid_verdicts = ("go", "kill", "hold", "recycle")
    if verdict not in valid_verdicts:
        raise Exception(f"Invalid verdict: {verdict}. Must be one of {valid_verdicts}")

    resolution = json.dumps(
        {
            "verdict": verdict,
            "notes": notes,
            "assumption_status": assumption_status or {},
            "evaluated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
    )

    async with _client(project_id) as c:
        r = await c.put(
            f"/api/checkpoints/{gate_id}/resolve",
            json={
                "resolution": resolution,
                "resolved_by": "brain",
                "rationale": f"Gate verdict: {verdict}",
            },
        )
        _raise_with_detail(r)

        # If any assumption invalidated, flag the mission's decision as stale
        invalidated = [k for k, v in (assumption_status or {}).items() if v == "invalidated"]
        stale_targets = []
        if invalidated:
            # Get the checkpoint to find the mission
            chk_r = await c.get(f"/api/checkpoints/{gate_id}")
            if chk_r.is_success:
                chk = chk_r.json()
                mission_id = chk.get("mission_id")
                if mission_id:
                    mis_r = await c.get(f"/api/missions/{mission_id}")
                    if mis_r.is_success:
                        mis = mis_r.json()
                        dec_id = mis.get("motivated_by_decision")
                        if dec_id:
                            for assumption in invalidated:
                                flag_r = await c.post(
                                    "/api/freshness/flag-stale",
                                    json={
                                        "entity_id": dec_id,
                                        "reason": f"Assumption invalidated at gate: {assumption}",
                                        "staleness": "yellow",
                                        "propagate": True,
                                    },
                                )
                                if flag_r.is_success:
                                    stale_targets.append(dec_id)

    verdict_icons = {"go": "✅", "kill": "❌", "hold": "⏸️", "recycle": "♻️"}
    icon = verdict_icons.get(verdict, "?")
    lines = [f"{icon} Gate {gate_id} evaluated: {verdict.upper()}", f"  Notes: {notes}"]
    if assumption_status:
        for assumption, status in assumption_status.items():
            status_icon = {"validated": "✓", "unvalidated": "?", "invalidated": "✗"}.get(
                status, "?"
            )
            lines.append(f"  [{status_icon}] {assumption}: {status}")
    if stale_targets:
        lines.append(
            f"  ⚠️ Flagged stale due to invalidated assumptions: {', '.join(stale_targets)}"
        )
    return "\n".join(lines)
