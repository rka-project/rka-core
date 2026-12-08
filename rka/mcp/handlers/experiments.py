"""Experiment, run, observation and execution-audit handlers.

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


@tool(category="experiments")
async def rka_get_experiments(
    experiment_id: str | None = None,
    status: str | None = None,
    limit: int = 50,
    *,
    project_id: str,
) -> str:
    """List experiments or fetch one detailed experiment."""
    async with _client(project_id) as c:
        if experiment_id:
            response = await c.get(f"/api/experiments/{experiment_id}")
        else:
            response = await c.get(
                "/api/experiments",
                params=_strip_none({"status": status, "limit": limit}),
            )
        _raise_with_detail(response)
    return json.dumps(response.json(), indent=2)


@tool(category="experiments")
async def rka_get_experiment_runs(
    run_id: str | None = None,
    experiment_id: str | None = None,
    status: str | None = None,
    limit: int = 50,
    *,
    project_id: str,
) -> str:
    """List experiment runs or fetch one run with events and observations."""
    async with _client(project_id) as c:
        if run_id:
            response = await c.get(f"/api/experiment-runs/{run_id}")
        else:
            response = await c.get(
                "/api/experiment-runs",
                params=_strip_none(
                    {
                        "experiment_id": experiment_id,
                        "status": status,
                        "limit": limit,
                    }
                ),
            )
        _raise_with_detail(response)
    return json.dumps(response.json(), indent=2)


@tool(category="experiments")
async def rka_get_experiment_observations(
    observation_id: str | None = None,
    run_id: str | None = None,
    direction: str | None = None,
    kind: str | None = None,
    claim_id: str | None = None,
    limit: int = 50,
    *,
    project_id: str,
) -> str:
    """List immutable observations or fetch evidence/review lineage for one."""
    async with _client(project_id) as c:
        if observation_id:
            response = await c.get(f"/api/experiment-observations/{observation_id}")
        else:
            response = await c.get(
                "/api/experiment-observations",
                params=_strip_none(
                    {
                        "run_id": run_id,
                        "direction": direction,
                        "kind": kind,
                        "claim_id": claim_id,
                        "limit": limit,
                    }
                ),
            )
        _raise_with_detail(response)
    return json.dumps(response.json(), indent=2)


@tool(category="experiments")
async def rka_create_experiment(payload: dict, *, project_id: str) -> str:
    """Create an experiment and immutable plan version 1."""
    async with _client(project_id) as c:
        response = await c.post("/api/experiments", json=payload)
        _raise_with_detail(response)
    return json.dumps(response.json(), indent=2)


@tool(category="experiments")
async def rka_append_experiment_plan(
    experiment_id: str,
    payload: dict,
    *,
    project_id: str,
) -> str:
    """Append a revision-guarded immutable plan version."""
    async with _client(project_id) as c:
        response = await c.post(
            f"/api/experiments/{experiment_id}/plans",
            json=payload,
        )
        _raise_with_detail(response)
    return json.dumps(response.json(), indent=2)


@tool(category="experiments")
async def rka_transition_experiment(
    experiment_id: str,
    payload: dict,
    *,
    project_id: str,
) -> str:
    """Transition a revision-guarded experiment lifecycle."""
    async with _client(project_id) as c:
        response = await c.post(
            f"/api/experiments/{experiment_id}/transition",
            json=payload,
        )
        _raise_with_detail(response)
    return json.dumps(response.json(), indent=2)


@tool(category="experiments")
async def rka_create_experiment_run(payload: dict, *, project_id: str) -> str:
    """Queue a run bound to one immutable experiment plan version."""
    async with _client(project_id) as c:
        response = await c.post("/api/experiment-runs", json=payload)
        _raise_with_detail(response)
    return json.dumps(response.json(), indent=2)


@tool(category="experiments")
async def rka_transition_experiment_run(
    run_id: str,
    payload: dict,
    *,
    project_id: str,
) -> str:
    """Append one revision-guarded run lifecycle event."""
    async with _client(project_id) as c:
        response = await c.post(
            f"/api/experiment-runs/{run_id}/transition",
            json=payload,
        )
        _raise_with_detail(response)
    return json.dumps(response.json(), indent=2)


@tool(category="experiments")
async def rka_record_experiment_observation(
    payload: dict,
    *,
    project_id: str,
) -> str:
    """Record one immutable observation; never infer claim support."""
    async with _client(project_id) as c:
        response = await c.post("/api/experiment-observations", json=payload)
        _raise_with_detail(response)
    return json.dumps(response.json(), indent=2)


@tool(category="experiments")
async def rka_record_execution_audit(payload: dict, *, project_id: str) -> str:
    """Record an independent, append-only audit of a mission, run or observation."""
    async with _client(project_id) as c:
        response = await c.post("/api/execution-audits", json=payload)
        _raise_with_detail(response)
    return json.dumps(response.json(), indent=2)


@tool(category="experiments")
async def rka_get_execution_audits(
    audit_id: str | None = None,
    target_type: str | None = None,
    target_id: str | None = None,
    verdict: str | None = None,
    limit: int = 50,
    offset: int = 0,
    *,
    project_id: str,
) -> str:
    """List execution audits, newest first, or fetch one."""
    async with _client(project_id) as c:
        if audit_id:
            response = await c.get(f"/api/execution-audits/{audit_id}")
        else:
            response = await c.get(
                "/api/execution-audits",
                params=_strip_none(
                    {
                        "target_type": target_type,
                        "target_id": target_id,
                        "verdict": verdict,
                        "limit": limit,
                        "offset": offset,
                    }
                ),
            )
        _raise_with_detail(response)
    return json.dumps(response.json(), indent=2)


@tool(category="experiments")
async def rka_add_evidence_locator(payload: dict, *, project_id: str) -> str:
    """Bind an observation to exact content-hashed evidence bytes."""
    async with _client(project_id) as c:
        response = await c.post("/api/evidence-locators", json=payload)
        _raise_with_detail(response)
    return json.dumps(response.json(), indent=2)
