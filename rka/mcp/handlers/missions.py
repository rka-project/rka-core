"""Mission lifecycle handlers: missions and reports.

Internal handlers reached through the typed ``rka_query`` / ``rka_execute``
dispatch; moved verbatim out of ``rka/mcp/server.py`` (#182).
``rka.mcp.server`` re-exports every name defined here.
"""

from __future__ import annotations

import json

from rka.models.mission import (
    MissionTask,
)
from rka.mcp.core import (
    _client,
    _raise_with_detail,
    _record_entity,
    MissionStatusLiteral,
    tool,
)


# ============================================================
# Mission Lifecycle
# ============================================================

# The two dict parameters below carry execution provenance only. Without a
# key filter a caller could pass `objective` or `status` through them and
# silently override the tool's own arguments.
_MISSION_PROVENANCE_KEYS = frozenset(
    {
        "executor_target",
        "executor_model",
        "workspace_ref",
        "base_commit_sha",
        "session_ref",
        "linked_experiment_id",
    }
)
_REPORT_EXECUTION_KEYS = frozenset(
    {
        "executor_meta",
        "commit_sha",
        "modified_files",
        "run_ids",
        "observation_ids",
        "artifact_refs",
    }
)


def _only(values: dict | None, allowed: frozenset[str]) -> dict:
    unknown = sorted(set(values or {}) - allowed)
    if unknown:
        raise ValueError(f"unsupported key(s) {unknown}; allowed: {sorted(allowed)}")
    return dict(values or {})


@tool(category="mission")
async def rka_create_mission(
    phase: str,
    objective: str,
    tasks: list[MissionTask] | None = None,
    context: str | None = None,
    acceptance_criteria: str | None = None,
    scope_boundaries: str | None = None,
    checkpoint_triggers: str | None = None,
    depends_on: str | None = None,
    motivated_by_decision: str | None = None,
    tags: list[str] | None = None,
    provenance_fields: dict | None = None,
    *,
    project_id: str,
) -> str:
    """PRIMARY FIELD: objective. Create a new mission for the Executor.

    PROVENANCE: Always provide `motivated_by_decision` to link the triggering decision.
    Include relevant decision IDs, journal entry IDs, and literature IDs in the `context`
    field so the Executor can read the full reasoning chain before starting work.

    Note for LLM callers: the primary mission body is `objective` —
    NOT `content`. Other write tools use different vocabularies for
    the body field (rka_add_note: content, rka_submit_checkpoint:
    description, rka_submit_report: summary); the canonical-name
    convention is documented per-tool in the docstring opener.

    Args:
        phase: Research phase
        objective: Clear mission objective
        tasks: Task list [{description, status}]
        context: Background context for the Executor — include decision IDs, journal IDs, and literature IDs that inform this mission
        acceptance_criteria: How to know when done
        scope_boundaries: What NOT to do
        checkpoint_triggers: When to escalate
        depends_on: Mission ID this depends on
        motivated_by_decision: Decision ID that triggered this mission (REQUIRED for provenance — creates motivated link)
        tags: Optional explicit tags for categorization
        provenance_fields: Optional execution provenance: executor_target,
            executor_model, workspace_ref, base_commit_sha, session_ref
            ({tool, session_id}), linked_experiment_id. Recorded only.
    """
    async with _client(project_id) as c:
        body = {
            "phase": phase,
            "objective": objective,
            # Coerce each task to a plain dict. Via the v2.7.0+ `rka_execute`
            # dispatch path (verb_dispatch -> _legacy("rka_create_mission")),
            # `tasks` arrive as plain dicts (CreateMissionArgs.tasks: list[dict]),
            # NOT MissionTask models — so a bare `task.model_dump()` raised
            # `'dict' object has no attribute 'model_dump'`. Accept both shapes.
            "tasks": [t.model_dump() if hasattr(t, "model_dump") else t for t in tasks]
            if tasks
            else None,
            "context": context,
            "acceptance_criteria": acceptance_criteria,
            "scope_boundaries": scope_boundaries,
            "checkpoint_triggers": checkpoint_triggers,
            "depends_on": depends_on,
            "motivated_by_decision": motivated_by_decision,
            "tags": tags,
            **_only(provenance_fields, _MISSION_PROVENANCE_KEYS),
        }
        r = await c.post("/api/missions", json={k: v for k, v in body.items() if v is not None})
        _raise_with_detail(r)
        d = r.json()
        n_tasks = len(d.get("tasks") or [])
        mid = d["id"]
        _record_entity("mission", mid, d["objective"])
        lines = [
            "MISSION CREATED",
            "",
            f"  ID:        {mid}",
            f"  Status:    {d.get('status', 'pending')}",
            f"  Enrich:    {d.get('enrichment_status', 'ready')}",
            f"  Objective: {d['objective'][:500]}",
            f"  Tasks:     {n_tasks}",
            "",
            f"Pass this ID to the Executor: {mid}",
        ]
        return "\n".join(lines)


@tool(category="mission")
async def rka_get_mission(id: str | None = None, *, project_id: str) -> str:
    """Get a mission. Returns the active mission if no ID given.

    Args:
        id: Mission ID (optional — defaults to currently active mission)
    """
    async with _client(project_id) as c:
        if id:
            r = await c.get(f"/api/missions/{id}")
            _raise_with_detail(r)
            return json.dumps(r.json(), indent=2)
        # No ID given: prefer active, fall back to most recent pending
        for status in ("active", "pending"):
            r = await c.get("/api/missions", params={"status": status, "limit": 1})
            _raise_with_detail(r)
            missions = r.json()
            if missions:
                return json.dumps(missions[0], indent=2)
        # JSON like the non-empty case, so the declared format always holds.
        return json.dumps({"mission": None, "message": "No active or pending mission."}, indent=2)


@tool(category="mission")
async def rka_update_mission_status(
    id: str,
    status: MissionStatusLiteral,
    tasks: list[MissionTask] | None = None,
    *,
    project_id: str,
) -> str:
    """PRIMARY FIELD: id (plus status for the transition). Update
    mission status and task progress.

    Args:
        id: Mission ID (PRIMARY FIELD — required addressing key)
        status: pending | active | complete | partial | blocked | cancelled
        tasks: Updated task list with progress
    """
    async with _client(project_id) as c:
        body = {"status": status}
        if tasks:
            # Accept both MissionTask models and plain dicts (the v2.7.0+
            # rka_execute dispatch passes dicts; see rka_create_mission).
            body["tasks"] = [t.model_dump() if hasattr(t, "model_dump") else t for t in tasks]
        r = await c.put(f"/api/missions/{id}", json=body)
        _raise_with_detail(r)
        return f"Mission {id} → {status}"


@tool(category="mission")
async def rka_update_mission(
    id: str,
    phase: str | None = None,
    objective: str | None = None,
    context: str | None = None,
    acceptance_criteria: str | None = None,
    scope_boundaries: str | None = None,
    checkpoint_triggers: str | None = None,
    depends_on: str | None = None,
    parent_mission_id: str | None = None,
    motivated_by_decision: str | None = None,
    tags: list[str] | None = None,
    provenance_fields: dict | None = None,
    *,
    project_id: str,
) -> str:
    """Update mission body fields. Wraps the post-Bug-A MissionService.update.

    For status + tasks, use the existing rka_update_mission_status tool —
    those have a separate lifecycle and validation path.

    Affordance D (Mission B / mis_01KR209WY4M6WQFEXRH79KC2ZF) — closes the
    MCP wrapper gap that the 2026-05-02 manifest pass flagged: prior to
    this tool, fields like motivated_by_decision could only be set at
    create time; retroactive updates required direct REST PUT against
    /api/missions/{id}.

    When motivated_by_decision is set, MissionService.update materializes
    the corresponding `motivated` entity_link parallel to create-path
    behavior (see Bug A commit 02d7348).

    Args:
        id: Mission ID
        phase: Research phase
        objective: Updated objective
        context: Background context for the Executor
        acceptance_criteria: How to know when done
        scope_boundaries: What NOT to do
        checkpoint_triggers: When to escalate
        depends_on: Mission ID this depends on
        parent_mission_id: Parent mission ID
        motivated_by_decision: Decision ID that triggered this mission
            (creates motivated entity_link)
        tags: Replacement tag list
    """
    async with _client(project_id) as c:
        body = {
            "phase": phase,
            "objective": objective,
            "context": context,
            "acceptance_criteria": acceptance_criteria,
            "scope_boundaries": scope_boundaries,
            "checkpoint_triggers": checkpoint_triggers,
            "depends_on": depends_on,
            "parent_mission_id": parent_mission_id,
            "motivated_by_decision": motivated_by_decision,
            "tags": tags,
            **_only(provenance_fields, _MISSION_PROVENANCE_KEYS),
        }
        filtered = {k: v for k, v in body.items() if v is not None}
        if not filtered:
            return f"Mission {id}: no fields to update."
        r = await c.put(f"/api/missions/{id}", json=filtered)
        _raise_with_detail(r)
        changed = list(filtered.keys())
        return f"Updated mission {id} fields={','.join(changed)}"


def _report_lines(value: str | list[str] | None) -> list[str] | None:
    """Normalise a report's list-or-lines field to a list of non-empty strings.

    Both shapes arrive and both are legitimate. This tool's own contract is
    newline-separated text, but the typed `submit_report` operation declares
    `list[str]` — matching `MissionReportCreate`, which is also `list[str]` —
    and the dispatcher passes that list straight through.

    Accepting only a string left `findings`, `anomalies` and `questions`
    unreachable from the typed surface: a list died here on `.strip()` with
    `'list' object has no attribute 'strip'`, a string was refused by the
    typed model before the call was ever emitted, and omitting them was the
    only thing that worked. Reports were filed with their findings silently
    dropped.

    Module-level rather than nested, so it can be tested without reaching
    into a closure.
    """
    if value is None:
        return None
    items = value if isinstance(value, list) else str(value).splitlines()
    cleaned = [str(item).strip() for item in items if str(item).strip()]
    return cleaned or None


@tool(category="mission")
async def rka_submit_report(
    mission_id: str,
    summary: str | None = None,
    findings: str | list[str] = "",
    anomalies: str | list[str] = "",
    questions: str | list[str] = "",
    codebase_state: str = "",
    recommended_next: str = "",
    *,
    content: str | None = None,  # v2.6.1 additive alias for summary
    execution: dict | None = None,
    project_id: str,
) -> str:
    """PRIMARY FIELD: summary. Submit an execution report for a
    completed mission.

    The summary is the main report body — put the full narrative there.
    Other fields are optional structured sections (one item per line).

    v2.6.1 — `summary` is now a first-class field on
    MissionReportCreate (was a schema-lie before: the MCP signature
    exposed `summary` but the Pydantic body had no such field; the
    wrapper synthesised it as `tasks_completed=[summary]`).
    Downstream readers will see both fields populated for one
    release as a migration window.

    Args:
        mission_id: Mission ID
        summary: Full report text — methodology, results, what was
            done (PRIMARY FIELD).
        findings: Key findings — a list, or newline-separated text (optional)
        anomalies: Unexpected observations — a list, or newline-separated text (optional)
        questions: Open questions for the PI — a list, or newline-separated text (optional)
        codebase_state: Description of codebase state after mission (optional)
        recommended_next: Suggested next steps as a single string (optional)
        content: v2.6.1 additive alias for `summary` — accepted so
            LLMs that extrapolate the universal "content is the body
            field" pattern from rka_add_note still succeed. Collision
            rule: explicit `summary` wins; supplying both with
            different values raises 400.

    Returns:
        The stored Mission JSON returned by the API. This readback includes
        the persisted report and any ``consistency_warnings`` caused by
        non-terminal task rows.
    """
    # v2.6.1 — additive `content` alias for `summary`.
    if summary is None and content is not None:
        summary = content
    elif summary is not None and content is not None and summary != content:
        raise ValueError(
            "rka_execute(operation='submit_report'): pass either `summary` or `content` "
            "(additive alias), not both with different values"
        )
    if not summary:
        raise ValueError(
            "rka_execute(operation='submit_report'): `summary` (or its alias `content`) is required"
        )

    body: dict = {
        # v2.6.1 — persist `summary` as a first-class field. Keep
        # tasks_completed=[summary] as back-compat for one release
        # so downstream readers that haven't migrated still see the
        # value where they expect it.
        "summary": summary,
        "tasks_completed": [summary],
        "findings": _report_lines(findings),
        "anomalies": _report_lines(anomalies),
        "questions": _report_lines(questions),
        "codebase_state": codebase_state.strip() or None,
        "recommended_next": recommended_next.strip() or None,
        # Execution evidence (executor_meta, commit_sha, modified_files,
        # run_ids, observation_ids, artifact_refs), passed through as given.
        **_only(execution, _REPORT_EXECUTION_KEYS),
    }
    body = {k: v for k, v in body.items() if v is not None}

    async with _client(project_id) as c:
        r = await c.post(
            f"/api/missions/{mission_id}/report",
            json=body,
        )
        _raise_with_detail(r)
        return json.dumps(r.json(), indent=2, default=str)


@tool(category="mission")
async def rka_get_report(mission_id: str | None = None, *, project_id: str) -> str:
    """Get mission report. Defaults to latest complete mission.

    Args:
        mission_id: Mission ID (optional)
    """
    async with _client(project_id) as c:
        if mission_id:
            r = await c.get(f"/api/missions/{mission_id}/report")
        else:
            # Get latest complete mission
            r = await c.get("/api/missions", params={"status": "complete", "limit": 1})
            _raise_with_detail(r)
            missions = r.json()
            if not missions:
                return json.dumps({"report": None, "message": "No completed missions."}, indent=2)
            r = await c.get(f"/api/missions/{missions[0]['id']}/report")
        _raise_with_detail(r)
        data = r.json()
        if data is None:
            return json.dumps({"report": None, "message": "No report found."}, indent=2)
        return json.dumps(data, indent=2)
