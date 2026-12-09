"""Mission lifecycle models."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from rka.models.execution_audit import AuditSummary


class MissionTask(BaseModel):
    """A single task within a mission."""

    description: str
    status: Literal["pending", "in_progress", "complete", "blocked", "skipped"] = "pending"
    commit_hash: str | None = None
    completed_at: str | None = None


# --- Execution provenance (issue #219) ------------------------------------
# Recorded metadata about who carried a mission out. Core stores it; it does
# not dispatch, resume or supervise an executor.

ShortText = Annotated[str, Field(min_length=1, max_length=512)]
# Abbreviated (7+) up to SHA-256 length. Stored lower-case, so the same commit
# written in another case is the same value.
CommitSha = Annotated[
    str, StringConstraints(strip_whitespace=True, to_lower=True, pattern=r"^[0-9a-fA-F]{7,64}$")
]


class SessionRef(BaseModel):
    """Handle an external executor can use to continue its own session."""

    model_config = ConfigDict(extra="forbid")

    tool: ShortText
    session_id: ShortText


class ExecutorMeta(BaseModel):
    """What the executor reports about its own run."""

    model_config = ConfigDict(extra="forbid")

    tool: ShortText
    model: ShortText | None = None
    session_id: ShortText | None = None
    exit_status: Literal["completed", "partial", "blocked", "failed"] | None = None
    commands_run: list[Annotated[str, Field(max_length=4000)]] = Field(
        default_factory=list, max_length=200
    )


class ArtifactRef(BaseModel):
    """A raw output the Brain can inspect first-hand."""

    model_config = ConfigDict(extra="forbid")

    path: Annotated[str, Field(min_length=1, max_length=2000)]
    artifact_id: ShortText | None = None
    # A bare hex digest, or one with an algorithm prefix such as "sha256:".
    content_hash: (
        Annotated[str, Field(pattern=r"^([a-z0-9]{2,16}:)?[0-9a-fA-F]{32,128}$")] | None
    ) = None
    description: Annotated[str, Field(max_length=2000)] | None = None


class MissionCreate(BaseModel):
    """Create a new mission.

    extra="forbid": undeclared fields raise 422 instead of silently stripping.
    Mirrors the MissionUpdate guard added by Bug A; closes the parallel
    CREATE-path silent-write hole identified by Mission C
    (mis_01KR43RX9KY11GAPTPPGK9XSDE).
    """

    model_config = ConfigDict(extra="forbid")

    phase: str
    objective: str
    tasks: list[MissionTask] | None = None
    context: str | None = None
    acceptance_criteria: str | None = None
    scope_boundaries: str | None = None
    checkpoint_triggers: str | None = None
    depends_on: str | None = None
    motivated_by_decision: str | None = None
    tags: list[str] = Field(default_factory=list)
    # Execution provenance. `executor_target` is free text; recommended values
    # are codex, claude_code, antigravity, human.
    executor_target: ShortText | None = None
    executor_model: ShortText | None = None
    workspace_ref: Annotated[str, Field(min_length=1, max_length=2000)] | None = None
    # The commit the work was dispatched from. Distinct from a task's
    # `commit_hash` (an intermediate commit) and the report's `commit_sha`
    # (the final HEAD).
    base_commit_sha: CommitSha | None = None
    session_ref: SessionRef | None = None
    linked_experiment_id: ShortText | None = None


class MissionUpdate(BaseModel):
    """Partial update for mission.

    extra="forbid": undeclared fields raise 422 instead of silently stripping.
    See mis_01KQJH9MB65AR0GSVPQBT8707X (silent-write-failure fix) for context.
    """

    model_config = ConfigDict(extra="forbid")

    status: Literal["pending", "active", "complete", "partial", "blocked", "cancelled"] | None = (
        None
    )
    tasks: list[MissionTask] | None = None
    objective: str | None = None
    phase: str | None = None
    context: str | None = None
    acceptance_criteria: str | None = None
    scope_boundaries: str | None = None
    checkpoint_triggers: str | None = None
    depends_on: str | None = None
    parent_mission_id: str | None = None
    motivated_by_decision: str | None = None
    tags: list[str] | None = None
    executor_target: ShortText | None = None
    executor_model: ShortText | None = None
    workspace_ref: Annotated[str, Field(min_length=1, max_length=2000)] | None = None
    base_commit_sha: CommitSha | None = None
    session_ref: SessionRef | None = None
    # "" unlinks the experiment, as it does for depends_on and
    # motivated_by_decision. null (or omitting the field) leaves it unchanged.
    linked_experiment_id: Annotated[str, Field(max_length=512)] | None = None


class MissionReportCreate(BaseModel):
    """Executor's structured report for a completed mission.

    extra="forbid" defense-in-depth — see MissionCreate for context.

    v2.6.1 — `summary` is now a first-class field on the schema. The
    MCP tool `rka_submit_report` previously exposed `summary: str` in
    its signature but synthesised it as `tasks_completed=[summary]`
    in the wrapper (rka/mcp/server.py:1313) — a schema-lie that
    misled any Brain LLM reading the canonical OpenAPI schema. Per
    the Phase-X²' polish roadmap (v2.6.x cycle, see
    orchestrator/docs/v2.6.x-roadmap.md §6), summary is now stored
    in its own field; the synthetic tasks_completed=[summary] wrap
    is retained for one release as a back-compat fallback for
    downstream readers that haven't migrated.
    """

    model_config = ConfigDict(extra="forbid")

    # v2.6.1 — first-class `summary` field. Was synthesised via
    # tasks_completed=[summary] pre-v2.6.1; both code paths populated
    # for one-release migration window.
    summary: str | None = None
    tasks_completed: list[str] | None = None
    findings: list[str] | None = None
    anomalies: list[str] | None = None
    questions: list[str] | None = None
    codebase_state: str | None = None
    recommended_next: str | None = None
    # Execution evidence. `commit_sha` is the final HEAD when the report was
    # submitted. `run_ids` / `observation_ids` must exist in the project.
    executor_meta: ExecutorMeta | None = None
    commit_sha: CommitSha | None = None
    modified_files: list[Annotated[str, Field(max_length=2000)]] | None = Field(
        default=None, max_length=2000
    )
    run_ids: list[ShortText] | None = Field(default=None, max_length=500)
    observation_ids: list[ShortText] | None = Field(default=None, max_length=2000)
    artifact_refs: list[ArtifactRef] | None = Field(default=None, max_length=500)


class MissionReport(BaseModel):
    """Stored mission report."""

    mission_id: str
    # v2.6.1 — first-class `summary` (see MissionReportCreate
    # docstring for the migration note).
    summary: str | None = None
    tasks_completed: list[str] | None = None
    findings: list[str] | None = None
    anomalies: list[str] | None = None
    questions: list[str] | None = None
    codebase_state: str | None = None
    recommended_next: str | None = None
    # Execution evidence. `commit_sha` is the final HEAD when the report was
    # submitted. `run_ids` / `observation_ids` must exist in the project.
    executor_meta: ExecutorMeta | None = None
    commit_sha: CommitSha | None = None
    modified_files: list[Annotated[str, Field(max_length=2000)]] | None = Field(
        default=None, max_length=2000
    )
    run_ids: list[ShortText] | None = Field(default=None, max_length=500)
    observation_ids: list[ShortText] | None = Field(default=None, max_length=2000)
    artifact_refs: list[ArtifactRef] | None = Field(default=None, max_length=500)
    submitted_at: str | None = None


class Mission(BaseModel):
    """Full mission record from database."""

    id: str
    project_id: str
    phase: str
    objective: str
    tasks: list[MissionTask] | None = None
    context: str | None = None
    acceptance_criteria: str | None = None
    scope_boundaries: str | None = None
    checkpoint_triggers: str | None = None
    status: str
    depends_on: str | None = None
    report: MissionReport | None = None
    iteration: int = 1
    parent_mission_id: str | None = None
    motivated_by_decision: str | None = None
    executor_target: str | None = None
    executor_model: str | None = None
    workspace_ref: str | None = None
    base_commit_sha: str | None = None
    session_ref: SessionRef | None = None
    linked_experiment_id: str | None = None
    # Latest independent audit of this mission; ``unverified`` when none exists.
    audit: AuditSummary = Field(default_factory=AuditSummary)
    tags: list[str] = Field(default_factory=list)
    consistency_warnings: list[str] = Field(default_factory=list)
    enrichment_status: Literal["pending", "ready", "failed"] = "ready"
    created_at: str | None = None
    completed_at: str | None = None
